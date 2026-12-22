"""Traduction des erreurs métier en réponses HTTP, toujours de la même forme."""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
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


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(errors.DomainError)
    async def domain_error(request: Request, exc: errors.DomainError) -> JSONResponse:
        status = _STATUS.get(type(exc), 400)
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
        log.error("erreur inattendue", exc_info=exc)
        return JSONResponse(error_body("internal", "Erreur interne."), status_code=500)
