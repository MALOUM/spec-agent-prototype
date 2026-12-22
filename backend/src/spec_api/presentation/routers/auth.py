from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Request, Response

from spec_api.application.auth import AuthContext, AuthUseCases
from spec_api.domain.errors import AuthenticationError, RateLimitedError
from spec_api.infrastructure.observability import LOGINS
from spec_api.infrastructure.settings import Settings
from spec_api.presentation.schemas import LoginIn, PasswordChangeIn, SessionOut, UserOut

router = APIRouter(prefix="/auth", tags=["auth"], route_class=DishkaRoute)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        # Le dernier élément est celui ajouté par notre propre proxy ; les précédents viennent du client.
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "inconnue"


@router.post("/login")
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    auth: FromDishka[AuthUseCases],
    settings: FromDishka[Settings],
) -> SessionOut:
    try:
        result = await auth.login(
            body.email, body.password, ip=client_ip(request), user_agent=request.headers.get("user-agent", "")
        )
    except AuthenticationError:
        LOGINS.labels("refusée").inc()
        raise
    except RateLimitedError:
        LOGINS.labels("limitée").inc()
        raise
    LOGINS.labels("réussie").inc()
    response.set_cookie(
        settings.cookie_name,
        result.token,
        max_age=settings.session_lifetime_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    return SessionOut(
        user=UserOut.of(result.user),
        csrf_token=result.session.csrf_token,
        expires_at=result.session.expires_at,
    )


@router.get("/me")
async def me(context: FromDishka[AuthContext]) -> SessionOut:
    return SessionOut(
        user=UserOut.of(context.user),
        csrf_token=context.session.csrf_token,
        expires_at=context.session.expires_at,
    )


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    context: FromDishka[AuthContext],
    auth: FromDishka[AuthUseCases],
    settings: FromDishka[Settings],
) -> None:
    await auth.logout(context)
    response.delete_cookie(
        settings.cookie_name, path="/", httponly=True, secure=settings.cookie_secure, samesite="strict"
    )


@router.post("/password", status_code=204)
async def change_password(
    body: PasswordChangeIn, context: FromDishka[AuthContext], auth: FromDishka[AuthUseCases]
) -> None:
    await auth.change_password(context, body.current_password, body.new_password)
