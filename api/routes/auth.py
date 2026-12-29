from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from api import visitors
from api.auth import COOKIE, CurrentUser, Services, User, check_password, end_session, start_session
from api.db.core import many, one
from api.paykart import SourceUnavailable

router = APIRouter(prefix="/auth", tags=["auth"])


class Login(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class DemoLogin(BaseModel):
    user_id: str = Field(max_length=40)


async def _limit(services: Services, request: Request) -> None:
    address = request.client.host if request.client else "unknown"
    if not await services.cache.allow(f"login:{address}", services.settings.rate_limit_logins_per_minute):
        raise HTTPException(429, "Too many attempts. Wait a minute and try again.")


async def _sign_in(services: Services, response: Response, user: User) -> dict[str, Any]:
    hours = services.settings.session_ttl_hours
    token = await start_session(services.db, user, hours)
    response.set_cookie(
        COOKIE, token, max_age=hours * 3600, httponly=True, samesite="lax", path="/",
        secure=services.settings.is_production,
    )  # fmt: skip
    return {"id": user.id, "name": user.name, "role": user.role}


@router.post("/login")
async def login(body: Login, request: Request, response: Response, services: Services) -> dict[str, Any]:
    await _limit(services, request)
    user = await check_password(services.db, body.email, body.password)
    if user is None:
        raise HTTPException(401, "That email and password do not match.")
    return await _sign_in(services, response, user)


@router.get("/demo-accounts")
async def demo_accounts(services: Services) -> list[dict[str, Any]]:
    if not services.settings.demo_login:
        return []
    async with services.db.service() as conn:
        return await many(
            conn,
            # A visitor's own demo is theirs alone: it is never listed here, and demo-login cannot open it.
            "SELECT u.id, u.display_name AS name, u.role FROM app.users u "
            "LEFT JOIN app.customers c ON c.id = u.customer_id "
            "WHERE u.role <> 'admin' AND c.visitor_since IS NULL ORDER BY u.role, u.id LIMIT 10",
        )


@router.post("/demo-login")
async def demo_login(
    body: DemoLogin, request: Request, response: Response, services: Services
) -> dict[str, Any]:
    if not services.settings.demo_login:
        raise HTTPException(404, "Demo sign-in is turned off.")
    await _limit(services, request)
    async with services.db.service() as conn:
        row = await one(
            conn,
            "SELECT u.* FROM app.users u LEFT JOIN app.customers c ON c.id = u.customer_id "
            "WHERE u.id = %s AND u.role <> 'admin' AND c.visitor_since IS NULL",
            (body.user_id,),
        )
    if row is None:
        raise HTTPException(404, "That demo account does not exist.")
    user = User(row["id"], row["email"], row["display_name"], row["role"], row["customer_id"])
    return await _sign_in(services, response, user)


@router.post("/demo-start")
async def demo_start(request: Request, response: Response, services: Services) -> dict[str, Any]:
    """Gives this visitor a new made-up customer and signs them in."""
    if not services.settings.demo_login:
        raise HTTPException(404, "Demo sign-in is turned off.")
    await _limit(services, request)
    if not await services.cache.allow("new-demos", services.settings.rate_limit_new_demos_per_hour, 3600):
        raise HTTPException(429, "Many people are trying the demo. Use one of the shared accounts for now.")
    try:
        user = await visitors.start(services.db, services.paykart)
    except SourceUnavailable as exc:
        raise HTTPException(503, "PayKart is not answering. Try again in a minute.") from exc
    return await _sign_in(services, response, user)


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response, services: Services) -> None:
    if token := request.cookies.get(COOKIE):
        await end_session(services.db, token)
    response.delete_cookie(COOKIE, path="/")


@router.get("/me")
async def me(user: CurrentUser) -> dict[str, Any]:
    return {"id": user.id, "name": user.name, "role": user.role}
