"""Erreurs métier. La couche présentation les traduit en réponses HTTP."""

from __future__ import annotations


class DomainError(Exception):
    code = "error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    code = "not_found"


class ConflictError(DomainError):
    code = "conflict"


class InvalidInputError(DomainError):
    code = "invalid_input"


class AuthenticationError(DomainError):
    code = "unauthenticated"


class CsrfError(DomainError):
    code = "csrf"


class PermissionDeniedError(DomainError):
    code = "forbidden"


class RateLimitedError(DomainError):
    code = "rate_limited"

    def __init__(self, message: str, retry_after_s: int) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class UpstreamError(DomainError):
    """Un service dont dépend l'API (Hatchet, S3, Langfuse, LiteLLM) n'a pas répondu correctement."""

    code = "upstream_unavailable"
