"""Comptes et sessions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from .apps import APP_IDS
from .errors import InvalidInputError

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 256


class Role(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if not _EMAIL.match(value):
        raise InvalidInputError("Adresse e-mail invalide.")
    return value


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise InvalidInputError(f"Le mot de passe doit faire au moins {MIN_PASSWORD_LENGTH} caractères.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise InvalidInputError("Mot de passe trop long.")
    if password.strip() != password or len(set(password)) < 5:
        raise InvalidInputError("Mot de passe trop simple.")


@dataclass
class User:
    id: str
    email: str
    display_name: str
    role: Role
    password_hash: str
    is_active: bool
    created_at: datetime
    # Applications ouvertes à ce compte par un administrateur.
    apps: tuple[str, ...] = field(default=())

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN

    @property
    def accessible_apps(self) -> tuple[str, ...]:
        """Un administrateur accède à toutes les applications."""
        return APP_IDS if self.is_admin else tuple(app for app in APP_IDS if app in self.apps)

    def can_access(self, app_id: str) -> bool:
        return app_id in self.accessible_apps


@dataclass
class Session:
    """Session côté serveur. Seule l'empreinte du jeton est conservée."""

    id: str
    user_id: str
    token_hash: str
    csrf_token: str
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime
    ip: str
    user_agent: str

    def is_valid(self, now: datetime, idle_timeout: timedelta) -> bool:
        return now < self.expires_at and now - self.last_seen_at < idle_timeout
