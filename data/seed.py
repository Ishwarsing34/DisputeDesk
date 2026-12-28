"""Demo data: five customers with a story each, plus ordinary traffic around them."""

from datetime import UTC, datetime

import psycopg

from api.auth import hash_password
from api.db.core import Database
from data.world import World, store

STAFF = [
    ("USR-REVIEWER", "reviewer@paykart.test", "Nisha Rao", "reviewer"),
    ("USR-ADMIN", "admin@paykart.test", "Dev Malhotra", "admin"),
]


def demo_world(as_of: datetime, *, customers: int = 200, transactions: int = 5000, seed: int = 7) -> World:
    world = World(seed, as_of)
    riya = world.customer("Riya Sharma")
    world.plant_duplicate(riya, "Chai Point", 500, days_ago=1)

    arjun = world.customer("Arjun Mehta")
    world.plant_separate_orders(arjun, "Metro Mart", 349, days_ago=2)

    meera = world.customer("Meera Iyer")
    world.plant_duplicate(meera, "Pixel Phones", 5000, days_ago=3)

    kabir = world.customer("Kabir Khan")
    world.plant_uncaptured(kabir, "Cine Star", 780, "pending", days_ago=1)
    refunded = world.plant_duplicate(kabir, "Book Barn", 420, days_ago=12)
    world.refund(refunded[1])

    ananya = world.customer("Ananya Das")
    world.plant_duplicate(ananya, "Zippy Cabs", 260, days_ago=2)
    world.plant_duplicate(ananya, "Fresh Basket", 1150, days_ago=5)
    world.plant_app_retry(ananya, "Kite Fashion", 1899, days_ago=4)

    for _ in range(customers - 5):
        world.customer()
    # Spread ordinary payments evenly; a few customers get a planted problem of their own.
    ids = [c.id for c in world.customers]
    for customer_id in world.random.sample(ids[5:], k=min(40, max(0, customers - 5))):
        merchant, rupees = world.random.choice(["Rail Snacks", "Toy Town"]), world.random.randint(60, 1900)
        plant = world.random.choice(
            [world.plant_duplicate, world.plant_separate_orders, world.plant_app_retry]
        )
        plant(customer_id, merchant, rupees, days_ago=world.random.randint(1, 40))
    left = transactions - len(world.payments)
    share, extra = divmod(max(left, 0), customers)
    for index, customer_id in enumerate(ids):
        world.noise(customer_id, share + (index < extra))
    return world


async def seed_demo(app_url: str, paykart_url: str, password: str, *, small: bool = False) -> World:
    size = {"customers": 20, "transactions": 200} if small else {}
    world = demo_world(datetime.now(UTC).replace(microsecond=0), **size)
    app, provider = Database(app_url, max_size=2), Database(paykart_url, max_size=2)
    await app.open()
    await provider.open()
    try:
        async with provider.service() as p, app.service() as a:
            await store(world, p, a)
            hashed = hash_password(password)
            for index, customer in enumerate(world.customers[:5], 1):
                first = customer.name.split()[0].lower()
                await a.execute(
                    "INSERT INTO app.users (id, email, display_name, password_hash, role, customer_id) "
                    "VALUES (%s, %s, %s, %s, 'customer', %s)",
                    (f"USR-C{index}", f"{first}@paykart.test", customer.name, hashed, customer.id),
                )
            for user_id, email, name, role in STAFF:
                await a.execute(
                    "INSERT INTO app.users (id, email, display_name, password_hash, role) VALUES (%s, %s, %s, %s, %s)",
                    (user_id, email, name, hashed, role),
                )
    finally:
        await app.close()
        await provider.close()
    return world


def clear_demo(owner_url: str) -> None:
    """Remove cases and payments, keep the policy index and saved eval reports."""
    with psycopg.connect(owner_url, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE app.customers, app.users, app.sessions, app.transactions, app.duplicate_groups, "
            "app.disputes, app.messages, app.dispute_files, app.refunds, app.agent_runs, app.reviews, "
            "app.audit_log, paykart.payments, paykart.refunds, agent_state.checkpoints, "
            "agent_state.checkpoint_blobs, agent_state.checkpoint_writes CASCADE"
        )
        conn.execute("UPDATE app.flags SET enabled = false, updated_by = NULL WHERE key = 'kill_switch'")
