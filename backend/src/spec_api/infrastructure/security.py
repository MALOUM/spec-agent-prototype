"""Hachage des mots de passe, jetons de session et limitation des tentatives de connexion."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime

from argon2 import PasswordHasher as Argon2
from argon2.exceptions import InvalidHashError, VerificationError

from spec_api.domain.errors import RateLimitedError


class Argon2PasswordHasher:
    """Argon2id avec les paramètres par défaut d'argon2-cffi (profil RFC 9106 « low memory »)."""

    def __init__(self) -> None:
        self._argon = Argon2()
        self._dummy = self._argon.hash(secrets.token_urlsafe(16))

    def hash(self, password: str) -> str:
        return str(self._argon.hash(password))

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            return bool(self._argon.verify(password_hash, password))
        except (VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        return bool(self._argon.check_needs_rehash(password_hash))

    def dummy_verify(self, password: str) -> None:
        self.verify(self._dummy, password)


class SecretsTokenService:
    def new_token(self) -> str:
        return secrets.token_urlsafe(32)

    def new_id(self) -> str:
        return uuid.uuid4().hex

    def fingerprint(self, token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class InMemoryLoginThrottle:
    """Fenêtre glissante en mémoire.

    Suffisant pour une seule instance de l'API ; avec plusieurs instances, déplacer ce compteur
    dans Redis ou Postgres.
    """

    def __init__(self, max_attempts: int, window_s: int, max_keys: int = 50_000) -> None:
        self._max = max_attempts
        self._window = window_s
        self._max_keys = max_keys
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _limit(self, key: str) -> int:
        # Le compteur par adresse IP seule est plus large : plusieurs personnes peuvent la partager.
        return self._max * 4 if key.startswith("ip|") else self._max

    def _prune(self, key: str, now: float) -> deque[float]:
        entries = self._failures[key]
        while entries and now - entries[0] > self._window:
            entries.popleft()
        return entries

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            entries = self._prune(key, now)
            if len(entries) >= self._limit(key):
                retry = int(self._window - (now - entries[0])) + 1
                raise RateLimitedError("Trop de tentatives. Réessayez plus tard.", retry_after_s=retry)
            if not entries:
                self._failures.pop(key, None)

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._failures) >= self._max_keys:
                self._failures.clear()
            self._prune(key, now).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
