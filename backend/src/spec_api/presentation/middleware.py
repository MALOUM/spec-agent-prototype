"""Garde-fous HTTP : en-têtes de sécurité et contrôle de l'origine des écritures."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import error_body

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
)


class SecurityMiddleware:
    """Ajoute les en-têtes de sécurité et refuse une écriture venue d'un autre site.

    Le cookie de session est déjà `SameSite=Strict` et chaque écriture exige le jeton CSRF ; ce
    contrôle de l'en-tête `Origin` est une troisième barrière, qui couvre aussi la connexion.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if scope["method"] not in SAFE_METHODS and not self._same_origin(headers):
            body = json.dumps(error_body("forbidden_origin", "Origine de la requête refusée.")).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"application/json"), *SECURITY_HEADERS],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [(name, value) for name, value in SECURITY_HEADERS if name not in present]
                message["headers"] = [*message.get("headers", []), *extra]
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    def _same_origin(headers: dict[str, str]) -> bool:
        origin = headers.get("origin")
        if origin is None:
            # Pas de navigateur (curl, tests) : le cookie SameSite et le jeton CSRF restent exigés.
            return headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
        host = headers.get("x-forwarded-host") or headers.get("host", "")
        return urlsplit(origin).netloc == host
