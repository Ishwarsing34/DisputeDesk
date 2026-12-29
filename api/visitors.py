"""A private demo for each visitor: a new made-up customer with one double charge of their own."""

from api.auth import User
from api.db.core import Database, must
from api.ids import new_id
from api.paykart import PayKart

KEEP_HOURS = 24
NO_LOGIN = "!"  # not a valid hash, so this account can never sign in with a password


async def start(db: Database, paykart: PayKart) -> User:
    account = await paykart.open_demo_account()
    user_id = new_id("USR")
    email = f"{user_id.lower()}@visitor.paykart.test"
    async with db.service() as conn:
        await conn.execute(
            "INSERT INTO app.customers (id, name, phone_masked, visitor_since) VALUES (%s, %s, %s, now())",
            (account.customer_id, account.name, account.phone_masked),
        )
        await conn.execute(
            "INSERT INTO app.users (id, email, display_name, password_hash, role, customer_id) "
            "VALUES (%s, %s, %s, %s, 'customer', %s)",
            (user_id, email, account.name, NO_LOGIN, account.customer_id),
        )
    return User(user_id, email, account.name, "customer", account.customer_id)


async def delete_old(db: Database, keep_hours: int = KEEP_HOURS) -> int:
    """Skips anyone still signed in or with a refund that has not settled."""
    async with db.service() as conn:
        row = await must(conn, "SELECT app.delete_old_visitors(%s) AS n", (keep_hours,))
    count: int = row["n"]
    return count
