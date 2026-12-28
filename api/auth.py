"""Sessions and roles. The browser holds a random token; the database holds only its hash."""

import asyncio
import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Cookie, Depends, HTTPException, Request

from api.container import Container
from api.db.core import Database, Row, one

COOKIE = "dd_session"
Role = Literal["customer", "reviewer", "admin"]
# OWASP's low-memory Argon2id setting, so a burst of logins cannot exhaust a small server.
_hasher = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1)
_DUMMY = _hasher.hash("no such user")


@dataclass(frozen=True)
class User:
    id: str
    email: str
    name: str
    role: Role
    customer_id: str | None


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _verify(stored: str, password: str) -> bool:
    try:
        return _hasher.verify(stored, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _user(row: Row) -> User:
    return User(row["id"], row["email"], row["display_name"], row["role"], row["customer_id"])


async def check_password(db: Database, email: str, password: str) -> User | None:
    async with db.service() as conn:
        row = await one(conn, "SELECT * FROM app.users WHERE email = %s", (email.lower(),))
    # Always do the slow check, so timing does not reveal which emails exist.
    ok = await asyncio.to_thread(_verify, row["password_hash"] if row else _DUMMY, password)
    return _user(row) if row and ok else None


async def start_session(db: Database, user: User, hours: int) -> str:
    token = secrets.token_urlsafe(32)
    async with db.service() as conn:
        await conn.execute("DELETE FROM app.sessions WHERE expires_at < now()")
        await conn.execute(
            "INSERT INTO app.sessions (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
            (_token_hash(token), user.id, datetime.now(UTC) + timedelta(hours=hours)),
        )
    return token


async def end_session(db: Database, token: str) -> None:
    async with db.service() as conn:
        await conn.execute("DELETE FROM app.sessions WHERE token_hash = %s", (_token_hash(token),))


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


Services = Annotated[Container, Depends(get_container)]


async def current_user(services: Services, dd_session: Annotated[str | None, Cookie()] = None) -> User:
    if dd_session:
        async with services.db.service() as conn:
            row = await one(
                conn,
                "SELECT u.* FROM app.sessions s JOIN app.users u ON u.id = s.user_id "
                "WHERE s.token_hash = %s AND s.expires_at > now()",
                (_token_hash(dd_session),),
            )
        if row:
            return _user(row)
    raise HTTPException(401, "Sign in to continue.")


CurrentUser = Annotated[User, Depends(current_user)]


async def customer(user: CurrentUser) -> User:
    if user.role != "customer" or not user.customer_id:
        raise HTTPException(403, "This page is for customers.")
    return user


async def reviewer(user: CurrentUser) -> User:
    if user.role not in ("reviewer", "admin"):
        raise HTTPException(403, "This page is for reviewers.")
    return user


async def admin(user: CurrentUser) -> User:
    if user.role != "admin":
        raise HTTPException(403, "This action is for admins.")
    return user


Customer = Annotated[User, Depends(customer)]
Reviewer = Annotated[User, Depends(reviewer)]
Admin = Annotated[User, Depends(admin)]
