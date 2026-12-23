"""Traduction des erreurs métier en réponses HTTP, toujours de la même forme."""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from starlette.exceptions import HTTPException

from spec_api.domain import errors

_STATUS: dict[type[errors.DomainError], int] = {
    errors.NotFoundError: 404,
    errors.ConflictError: 409,
    errors.InvalidInputError: 422,
    errors.AuthenticationError: 401,
    errors.CsrfError: 403,
    errors.PermissionDeniedError: 403,
    errors.RateLimitedError: 429,
    errors.UpstreamError: 502,
}

log = structlog.get_logger("api")


def error_body(code: str, message: str, details: object | None = None) -> dict[str, object]:
    body: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return {"error": body}


def _database_is_down(exc: BaseException) -> bool:
    """Connexion refusée, coupée ou base en cours d'arrêt, où que l'erreur soit emballée."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (InterfaceError, OperationalError, ConnectionError)):
            return True
        if isinstance(current, DBAPIError) and current.connection_invalidated:
            return True
        if type(current).__module__.startswith("asyncpg") and "Connection" in type(current).__name__:
            return True
        # Nom d'hôte introuvable ou délai dépassé pendant la connexion : l'erreur sort du pilote
        # de la base sans être emballée.
        if isinstance(current, (OSError, TimeoutError)) and _raised_by_database_driver(current):
            return True
        current = current.__cause__ or current.__context__
    return False


def _raised_by_database_driver(exc: BaseException) -> bool:
    frame = exc.__traceback__
    while frame is not None:
        filename = frame.tb_frame.f_code.co_filename
        if "asyncpg" in filename or "sqlalchemy" in filename:
            return True
        frame = frame.tb_next
    return False


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(errors.DomainError)
    async def domain_error(request: Request, exc: errors.DomainError) -> JSONResponse:
        # La classe la plus proche gagne : une erreur Jira est une erreur de service amont.
        status = next((_STATUS[cls] for cls in type(exc).__mro__ if cls in _STATUS), 400)
        headers = {}
        if isinstance(exc, errors.RateLimitedError):
            headers["Retry-After"] = str(exc.retry_after_s)
        if status >= 500:
            log.warning("service amont en erreur", code=exc.code, message=exc.message)
        return JSONResponse(error_body(exc.code, exc.message), status_code=status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Ni la valeur reçue ni le contexte interne ne sont renvoyés : seulement le champ et la raison.
        details = [
            {"field": ".".join(str(part) for part in error["loc"][1:]), "reason": error["msg"]}
            for error in exc.errors()
        ]
        return JSONResponse(error_body("invalid_input", "Requête invalide.", details), status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed", 413: "too_large"}.get(exc.status_code, "error")
        return JSONResponse(error_body(code, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        if _database_is_down(exc):
            log.warning("base de données injoignable", error=type(exc).__name__)
            return JSONResponse(
                error_body(
                    "database_unavailable",
                    "La base de données ne répond pas. Réessayez dans un instant ; "
                    "si la panne dure, vérifiez le service postgres.",
                ),
                status_code=503,
                headers={"Retry-After": "5"},
            )
        log.error("erreur inattendue", exc_info=exc)
        return JSONResponse(error_body("internal", "Erreur interne."), status_code=500)
