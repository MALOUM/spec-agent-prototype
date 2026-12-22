"""Cas d'usage : connexion, session, déconnexion, changement de mot de passe."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import timedelta

from spec_api.domain.errors import AuthenticationError, CsrfError, InvalidInputError
from spec_api.domain.users import Session, User, check_password_policy, normalize_email

from .ports import (
    Clock,
    LoginThrottle,
    PasswordHasher,
    SessionRepository,
    TokenService,
    UnitOfWork,
    UserRepository,
)

# Les écritures de `last_seen_at` sont espacées : une requête sur deux n'a pas à écrire en base.
TOUCH_INTERVAL = timedelta(seconds=60)


@dataclass(frozen=True)
class SessionPolicy:
    lifetime: timedelta
    idle_timeout: timedelta


@dataclass(frozen=True)
class AuthContext:
    """Utilisateur authentifié pour la requête en cours."""

    user: User
    session: Session


@dataclass(frozen=True)
class LoginResult:
    user: User
    session: Session
    token: str  # jeton en clair : transmis une seule fois, dans le cookie


class AuthUseCases:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        hasher: PasswordHasher,
        tokens: TokenService,
        throttle: LoginThrottle,
        clock: Clock,
        uow: UnitOfWork,
        policy: SessionPolicy,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._hasher = hasher
        self._tokens = tokens
        self._throttle = throttle
        self._clock = clock
        self._uow = uow
        self._policy = policy

    async def login(self, email: str, password: str, *, ip: str, user_agent: str) -> LoginResult:
        failure = AuthenticationError("E-mail ou mot de passe incorrect.")
        try:
            email = normalize_email(email)
        except InvalidInputError:
            raise failure from None
        key = f"{ip}|{email}"
        self._throttle.check(key)
        self._throttle.check(f"ip|{ip}")

        user = await self._users.get_by_email(email)
        if user is None or not user.is_active:
            self._hasher.dummy_verify(password)
            self._record_failure(key, ip)
            raise failure
        if not self._hasher.verify(user.password_hash, password):
            self._record_failure(key, ip)
            raise failure
        self._throttle.reset(key)

        if self._hasher.needs_rehash(user.password_hash):
            user.password_hash = self._hasher.hash(password)
            await self._users.update(user)

        now = self._clock.now()
        await self._sessions.delete_expired(now)
        token = self._tokens.new_token()
        session = Session(
            id=self._tokens.new_id(),
            user_id=user.id,
            token_hash=self._tokens.fingerprint(token),
            csrf_token=self._tokens.new_token(),
            created_at=now,
            expires_at=now + self._policy.lifetime,
            last_seen_at=now,
            ip=ip[:64],
            user_agent=user_agent[:300],
        )
        await self._sessions.add(session)
        await self._uow.commit()
        return LoginResult(user=user, session=session, token=token)

    def _record_failure(self, key: str, ip: str) -> None:
        self._throttle.record_failure(key)
        self._throttle.record_failure(f"ip|{ip}")

    async def authenticate(self, token: str | None) -> AuthContext:
        if not token:
            raise AuthenticationError("Connexion requise.")
        session = await self._sessions.get_by_token_hash(self._tokens.fingerprint(token))
        now = self._clock.now()
        if session is None:
            raise AuthenticationError("Session inconnue ou expirée.")
        if not session.is_valid(now, self._policy.idle_timeout):
            await self._sessions.delete(session.id)
            await self._uow.commit()
            raise AuthenticationError("Session expirée.")
        user = await self._users.get(session.user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("Compte désactivé.")
        if now - session.last_seen_at > TOUCH_INTERVAL:
            await self._sessions.touch(session.id, now)
            await self._uow.commit()
        return AuthContext(user=user, session=session)

    @staticmethod
    def check_csrf(context: AuthContext, header_token: str | None) -> None:
        if not header_token or not hmac.compare_digest(context.session.csrf_token, header_token):
            raise CsrfError("Jeton CSRF absent ou invalide.")

    async def logout(self, context: AuthContext) -> None:
        await self._sessions.delete(context.session.id)
        await self._uow.commit()

    async def change_password(self, context: AuthContext, current: str, new: str) -> None:
        if not self._hasher.verify(context.user.password_hash, current):
            raise InvalidInputError("Mot de passe actuel incorrect.")
        check_password_policy(new)
        if hmac.compare_digest(current, new):
            raise InvalidInputError("Le nouveau mot de passe doit être différent de l'ancien.")
        context.user.password_hash = self._hasher.hash(new)
        await self._users.update(context.user)
        # Les autres sessions du compte sont fermées : un mot de passe changé doit couper un accès volé.
        await self._sessions.delete_for_user(context.user.id, except_session_id=context.session.id)
        await self._uow.commit()
