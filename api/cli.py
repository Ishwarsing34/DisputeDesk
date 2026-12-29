"""Commands: python -m api.cli <command>"""

import argparse
import asyncio
import sys
from collections.abc import Coroutine
from typing import Any

from fastapi import FastAPI
from pydantic import SecretStr

from api.config import ConfigError, Settings, get_settings

# psycopg's async mode needs a selector loop, which is not the default on Windows.
LOOP = asyncio.SelectorEventLoop
PAYKART_PORT = 8481


def run(coroutine: Coroutine[Any, Any, Any]) -> Any:
    with asyncio.Runner(loop_factory=LOOP) as runner:
        return runner.run(coroutine)


def _need(value: SecretStr | None, name: str) -> str:
    if value is None:
        raise ConfigError(f"{name} is required for this command. See ENV_SETUP.md.")
    return value.get_secret_value()


def _migrate(settings: Settings) -> None:
    from api.db.setup import prepare_database

    prepare_database(
        _need(settings.database_owner_url, "DATABASE_OWNER_URL"),
        settings.database_url.get_secret_value(),
        _need(settings.paykart_database_url, "PAYKART_DATABASE_URL"),
    )
    print("Database is up to date.")


async def _ingest(settings: Settings) -> None:
    from api.container import build_embedder
    from api.db.core import Database
    from api.rag.ingest import ingest

    db = Database(settings.database_url.get_secret_value(), max_size=2)
    await db.open()
    try:
        embedder = build_embedder(settings)
        count = await ingest(db, embedder)
        print(f"Loaded {count} policy clauses with {embedder.name}.")
    finally:
        await db.close()


def _seed(settings: Settings, *, small: bool) -> None:
    from data.seed import clear_demo, seed_demo

    password = _need(settings.demo_password, "DEMO_PASSWORD")
    clear_demo(_need(settings.database_owner_url, "DATABASE_OWNER_URL"))
    world = run(
        seed_demo(
            settings.database_url.get_secret_value(),
            _need(settings.paykart_database_url, "PAYKART_DATABASE_URL"),
            password,
            small=small,
        )
    )
    print(f"Seeded {len(world.customers)} customers and {len(world.payments)} synthetic payments.")


async def _serve(app: Any, host: str, port: int) -> None:
    import uvicorn

    config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False)
    await uvicorn.Server(config).serve()


async def _worker(*, handle_signals: bool) -> None:
    from arq.worker import Worker

    from api.worker import shutdown, worker_settings

    worker = Worker(**worker_settings(), handle_signals=handle_signals)
    try:
        await worker.async_run()
    finally:
        try:
            await worker.close()
        except Exception:  # without Redis it gives up before closing our database connections
            if "services" in worker.ctx:
                await shutdown(worker.ctx)
            raise


def _mock_paykart(settings: Settings) -> FastAPI:
    from mock_paykart.app import create_app

    return create_app(
        _need(settings.paykart_database_url, "PAYKART_DATABASE_URL"),
        settings.paykart_api_key.get_secret_value(),
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m api.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create roles and tables")
    commands.add_parser("ingest", help="load the policy into the search index")
    seed = commands.add_parser("seed", help="DELETE demo cases and create fresh synthetic data")
    seed.add_argument("--small", action="store_true", help="20 customers and 200 payments")
    commands.add_parser("setup", help="migrate, ingest, and seed if the database is empty")
    commands.add_parser("worker", help="run background jobs")
    for name, port in (("serve", 8020), ("mock-paykart", PAYKART_PORT), ("hosted", 8020)):
        server = commands.add_parser(name)
        server.add_argument("--host", default="127.0.0.1")
        server.add_argument("--port", type=int, default=port)
    args = parser.parse_args()
    try:
        settings = get_settings()
        if args.command == "migrate":
            _migrate(settings)
        elif args.command == "ingest":
            run(_ingest(settings))
        elif args.command == "seed":
            _seed(settings, small=args.small)
        elif args.command == "setup":
            _migrate(settings)
            run(_ingest(settings))
            if run(_is_empty(settings)):
                _seed(settings, small=False)
        elif args.command == "worker":
            run(_worker(handle_signals=sys.platform != "win32"))
        elif args.command == "serve":
            from api.main import create_app

            run(_serve(create_app(settings), args.host, args.port))
        elif args.command == "mock-paykart":
            run(_serve(_mock_paykart(settings), args.host, args.port))
        elif args.command == "hosted":
            from api.hosted import serve_all
            from api.main import create_app

            run(
                serve_all(
                    create_app(settings),
                    _mock_paykart(settings),
                    lambda: _worker(handle_signals=False),
                    host=args.host,
                    port=args.port,
                    paykart_port=PAYKART_PORT,
                )
            )
    except ConfigError as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        pass


async def _is_empty(settings: Settings) -> bool:
    from api.db.core import Database, one

    db = Database(settings.database_url.get_secret_value(), max_size=2)
    await db.open()
    try:
        async with db.service() as conn:
            return await one(conn, "SELECT 1 FROM app.customers LIMIT 1") is None
    finally:
        await db.close()


if __name__ == "__main__":
    main()
