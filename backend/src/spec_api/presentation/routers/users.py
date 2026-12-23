from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from spec_api.application.auth import AuthContext
from spec_api.application.users import UserUseCases
from spec_api.domain.users import Role
from spec_api.presentation.schemas import UserCreateIn, UserOut, UserUpdateIn

router = APIRouter(prefix="/users", tags=["users"], route_class=DishkaRoute)


@router.get("")
async def list_users(context: FromDishka[AuthContext], users: FromDishka[UserUseCases]) -> list[UserOut]:
    return [UserOut.of(user) for user in await users.all(context.user)]


@router.post("", status_code=201)
async def create_user(
    body: UserCreateIn, context: FromDishka[AuthContext], users: FromDishka[UserUseCases]
) -> UserOut:
    user = await users.create(
        context.user,
        email=body.email,
        display_name=body.display_name,
        password=body.password,
        role=Role(body.role),
        apps=body.apps,
    )
    return UserOut.of(user)


@router.patch("/{user_id}")
async def update_user(
    user_id: str, body: UserUpdateIn, context: FromDishka[AuthContext], users: FromDishka[UserUseCases]
) -> UserOut:
    user = await users.update(
        context.user,
        user_id,
        display_name=body.display_name,
        role=Role(body.role) if body.role else None,
        is_active=body.is_active,
        password=body.password,
        apps=body.apps,
    )
    return UserOut.of(user)
