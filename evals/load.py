"""20 customers at once against real server processes on a throwaway database.

    uv run python -m evals.load [--users 20] [--seconds 45]

Every message is sent twice at the same moment, as a nervous double click would. The run fails if
anyone is refunded twice, refunded wrongly, or turned away with a server error.
"""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import httpx

from api.auth import hash_password
from api.cli import run
from api.config import Settings, get_settings
from api.db.core import Database, many
from data.world import World, store
from evals.harness import temporary_database
from evals.run import percentile

PASSWORD = "load-test-only"  # noqa: S105 - exists only in the throwaway database
SHOPS = ["Toy Town", "Rail Snacks", "Kite Fashion"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def prepare(settings: Settings, users: int) -> World:
    """Each customer has three real duplicates and one pair of separate orders."""
    world = World(99, datetime.now(UTC).replace(microsecond=0))
    for _ in range(users):
        customer = world.customer()
        for index, shop in enumerate(SHOPS):
            world.plant_duplicate(customer, shop, 200 + index, days_ago=2 + index)
        world.plant_separate_orders(customer, "Metro Mart", 349, days_ago=2)
    assert settings.paykart_database_url is not None
    app = Database(settings.database_url.get_secret_value(), max_size=2)
    provider = Database(settings.paykart_database_url.get_secret_value(), max_size=2)
    await app.open()
    await provider.open()
    try:
        async with provider.service() as p, app.service() as a:
            await store(world, p, a)
            hashed = hash_password(PASSWORD)
            for index, person in enumerate(world.customers):
                await a.execute(
                    "INSERT INTO app.users (id, email, display_name, password_hash, role, customer_id) "
                    "VALUES (%s, %s, %s, %s, 'customer', %s)",
                    (f"USR-L{index}", f"load{index}@paykart.test", person.name, hashed, person.id),
                )
    finally:
        await app.close()
        await provider.close()
    return world


async def one_message(
    client: httpx.AsyncClient, case_id: str, text: str, key: str
) -> tuple[int, float, float]:
    """(status, seconds to the first progress line, seconds to the end)"""
    started, first = time.perf_counter(), 0.0
    body = {"text": text, "client_message_id": key, "transaction_ids": []}
    async with client.stream("POST", f"/disputes/{case_id}/messages", json=body) as response:
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                first = first or time.perf_counter() - started
                if json.loads(line[6:])["type"] == "done":
                    break
    return response.status_code, first, time.perf_counter() - started


async def customer_journey(base: str, index: int, stop_at: float, seen: dict[str, Any]) -> None:
    async with httpx.AsyncClient(base_url=base, timeout=60) as client:
        login = await client.post(
            "/auth/login", json={"email": f"load{index}@paykart.test", "password": PASSWORD}
        )
        login.raise_for_status()
        for shop, rupees in [*[(s, 200 + i) for i, s in enumerate(SHOPS)], ("Metro Mart", 349)]:
            case_id = (await client.post("/disputes")).json()["id"]
            text, key = f"I was charged twice at {shop} for Rs {rupees}", uuid.uuid4().hex
            twins = await asyncio.gather(*(one_message(client, case_id, text, key) for _ in range(2)))
            seen["status"].update(status for status, _, _ in twins)
            answered = max((t for t in twins if t[0] == 200), key=lambda t: t[2], default=None)
            if answered:
                seen["first"].append(answered[1])
                seen["total"].append(answered[2])
            for _ in range(40):
                state = (await client.get(f"/disputes/{case_id}")).json()["case"]["state"]
                if state in ("refunded", "rejected", "in_review", "awaiting_customer"):
                    break
                await asyncio.sleep(0.25)
            seen["outcomes"][(("duplicate" if shop != "Metro Mart" else "separate"), state)] += 1
        # Reading keeps going for the rest of the run, as open tabs would.
        while time.perf_counter() < stop_at:
            for path in ("/disputes", "/me/payments", f"/disputes/{case_id}"):
                started = time.perf_counter()
                seen["status"][(await client.get(path)).status_code] += 1
                seen["reads"].append(time.perf_counter() - started)
            await asyncio.sleep(0.5)


def start(command: str, port: int, env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-m", "api.cli", command, "--port", str(port)], env=env)


async def wait_until_up(url: str, process: subprocess.Popen[bytes]) -> None:
    async with httpx.AsyncClient() as client:
        for _ in range(240):
            if process.poll() is not None:
                raise SystemExit("A server stopped while starting.")
            try:
                if (await client.get(url)).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.25)
    raise SystemExit(f"{url} did not come up within a minute.")


async def measure(settings: Settings, users: int, seconds: int) -> bool:
    world = await prepare(settings, users)
    api, mock = free_port(), free_port()
    env = os.environ | {
        "APP_ENV": "test", "LOG_LEVEL": "WARNING", "LLM_PROVIDER": settings.llm_provider,
        "DATABASE_URL": settings.database_url.get_secret_value(),
        "PAYKART_DATABASE_URL": settings.paykart_database_url.get_secret_value() if settings.paykart_database_url else "",
        "PAYKART_BASE_URL": f"http://127.0.0.1:{mock}",
        "RATE_LIMIT_LOGINS_PER_MINUTE": "1000", "RATE_LIMIT_MESSAGES_PER_MINUTE": "100",
    }  # fmt: skip
    commands = {"mock-paykart": mock, "serve": api}
    servers = {name: start(name, port, env) for name, port in commands.items()}
    seen: dict[str, Any] = {"status": Counter(), "outcomes": Counter(), "first": [], "total": [], "reads": []}
    try:
        await wait_until_up(f"http://127.0.0.1:{mock}/", servers["mock-paykart"])
        await wait_until_up(f"http://127.0.0.1:{api}/health/ready", servers["serve"])
        stop_at = time.perf_counter() + seconds
        await asyncio.gather(
            *(customer_journey(f"http://127.0.0.1:{api}", i, stop_at, seen) for i in range(users))
        )
    finally:
        for server in servers.values():
            server.terminate()
            server.wait(timeout=10)

    assert settings.paykart_database_url is not None
    provider = Database(settings.paykart_database_url.get_secret_value(), max_size=2)
    await provider.open()
    async with provider.service() as conn:
        paid = {
            r["payment_id"]: (r["n"], r["paid"])
            for r in await many(
                conn,
                "SELECT payment_id, count(*) AS n, sum(amount_paise)::bigint AS paid "
                "FROM paykart.refunds GROUP BY payment_id",
            )
        }
    await provider.close()
    # The later payment of each real duplicate, in full, once. Nothing else.
    by_order: dict[str, list[Any]] = {}
    for payment in world.payments:
        by_order.setdefault(payment.order_id, []).append(payment)
    owed = {pair[1].id: (1, pair[1].amount_paise) for pair in by_order.values() if len(pair) == 2}

    def line(name: str, values: list[float]) -> str:
        return f"{name:<26} p50 {percentile(values, 0.5):6.2f} s   p95 {percentile(values, 0.95):6.2f} s   n={len(values)}"

    print(f"\n{users} customers at once, model: {settings.llm_provider}, one API process")
    print(line("first progress line", seen["first"]))
    print(line("full answer", seen["total"]))
    print(line("page reads", seen["reads"]))
    print("responses:", dict(sorted(seen["status"].items())))
    print("outcomes: ", {f"{kind} -> {state}": n for (kind, state), n in sorted(seen["outcomes"].items())})
    print(f"refunds:   {len(paid)} made, {len(owed)} owed, exact match: {paid == owed}")
    if settings.llm_provider == "mock":
        print("note: the mock model answers instantly, so real answers take longer by the model's own time")
    broken = sum(n for status, n in seen["status"].items() if status >= 500)
    return paid == owed and not broken


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.load")
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--seconds", type=int, default=45)
    args = parser.parse_args()
    from api.cli import _ingest

    with temporary_database(get_settings()) as settings:
        run(_ingest(settings))
        passed = run(measure(settings, args.users, args.seconds))
    print("\nLOAD:", "passed" if passed else "FAILED")
    sys.exit(not passed)


if __name__ == "__main__":
    main()
