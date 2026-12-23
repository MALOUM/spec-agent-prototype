"""Garde d'accès à une application du portail, posée sur ses routeurs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from dishka.integrations.fastapi import FromDishka, inject

from spec_api.application.auth import AuthContext
from spec_api.application.users import require_app


def app_access(app_id: str) -> Callable[..., Awaitable[None]]:
    """Dépendance FastAPI : 403 si le compte n'a pas accès à l'application."""

    @inject
    async def guard(context: FromDishka[AuthContext]) -> None:
        require_app(context.user, app_id)

    return guard
