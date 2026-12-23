"""Cas d'usage : gestion des comptes par un administrateur."""

from __future__ import annotations

from spec_api.domain.apps import normalize_apps
from spec_api.domain.errors import ConflictError, InvalidInputError, NotFoundError, PermissionDeniedError
from spec_api.domain.users import Role, User, check_password_policy, normalize_email

from .ports import Clock, PasswordHasher, SessionRepository, TokenService, UnitOfWork, UserRepository


def require_app(actor: User, app_id: str) -> None:
    if not actor.can_access(app_id):
        raise PermissionDeniedError("Vous n'avez pas accès à cette application.")


def require_admin(actor: User) -> None:
    if not actor.is_admin:
        raise PermissionDeniedError("Action réservée aux administrateurs.")


class UserUseCases:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        hasher: PasswordHasher,
        tokens: TokenService,
        clock: Clock,
        uow: UnitOfWork,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._hasher = hasher
        self._tokens = tokens
        self._clock = clock
        self._uow = uow

    async def all(self, actor: User) -> list[User]:
        require_admin(actor)
        return await self._users.all()

    async def create(
        self,
        actor: User,
        *,
        email: str,
        display_name: str,
        password: str,
        role: Role,
        apps: list[str] | None = None,
    ) -> User:
        require_admin(actor)
        return await self._create(
            email=email, display_name=display_name, password=password, role=role, apps=apps or []
        )

    async def _create(
        self, *, email: str, display_name: str, password: str, role: Role, apps: list[str]
    ) -> User:
        granted = normalize_apps(apps)
        email = normalize_email(email)
        name = display_name.strip() or email.split("@")[0]
        if len(name) > 80:
            raise InvalidInputError("Nom trop long.")
        check_password_policy(password)
        if await self._users.get_by_email(email):
            raise ConflictError("Un compte existe déjà avec cette adresse.")
        user = User(
            id=self._tokens.new_id(),
            email=email,
            display_name=name,
            role=role,
            password_hash=self._hasher.hash(password),
            is_active=True,
            created_at=self._clock.now(),
            apps=granted,
        )
        await self._users.add(user)
        await self._uow.commit()
        return user

    async def update(
        self,
        actor: User,
        user_id: str,
        *,
        display_name: str | None = None,
        role: Role | None = None,
        is_active: bool | None = None,
        password: str | None = None,
        apps: list[str] | None = None,
    ) -> User:
        require_admin(actor)
        user = await self._users.get(user_id)
        if user is None:
            raise NotFoundError("Compte introuvable.")
        demotes = (role is not None and role is not Role.ADMIN) or is_active is False
        if user.is_admin and user.is_active and demotes and await self._users.count_active_admins() <= 1:
            raise ConflictError("Impossible de retirer le dernier administrateur actif.")
        if display_name is not None:
            name = display_name.strip()
            if not 1 <= len(name) <= 80:
                raise InvalidInputError("Nom invalide.")
            user.display_name = name
        if role is not None:
            user.role = role
        if apps is not None:
            user.apps = normalize_apps(apps)
        if password is not None:
            check_password_policy(password)
            user.password_hash = self._hasher.hash(password)
        if is_active is not None:
            user.is_active = is_active
        await self._users.update(user)
        if password is not None or is_active is False:
            await self._sessions.delete_for_user(user.id)
        await self._uow.commit()
        return user

    async def ensure_first_admin(self, email: str, password: str) -> User | None:
        """Crée le premier administrateur si la base ne contient aucun compte."""
        if await self._users.count() > 0:
            return None
        return await self._create(
            email=email, display_name="Administrateur", password=password, role=Role.ADMIN, apps=[]
        )
