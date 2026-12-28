"""Create the restricted roles, run migrations, and prepare LangGraph's checkpoint tables."""

from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
APP_ROLE, PAYKART_ROLE = "disputedesk_app", "paykart_app"


def _password_for(url: str, role: str) -> str:
    parts = urlsplit(url)
    if parts.username != role or not parts.password:
        raise ValueError(f"the database URL must log in as {role!r} with a password")
    return unquote(parts.password)


def prepare_database(owner_url: str, app_url: str, paykart_url: str) -> None:
    passwords = {
        APP_ROLE: _password_for(app_url, APP_ROLE),
        PAYKART_ROLE: _password_for(paykart_url, PAYKART_ROLE),
    }
    with psycopg.connect(owner_url, autocommit=True) as conn:
        for role, password in passwords.items():
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            verb = "ALTER" if exists else "CREATE"
            conn.execute(
                sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(  # type: ignore[arg-type]
                    sql.Identifier(role), sql.Literal(password)
                )
            )

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "api" / "db" / "migrations"))
    config.set_main_option("sqlalchemy.url", owner_url.replace("%", "%%"))
    command.upgrade(config, "head")

    with psycopg.connect(
        owner_url, autocommit=True, prepare_threshold=0, row_factory=dict_row,
        options="-c search_path=agent_state",
    ) as conn:  # fmt: skip
        PostgresSaver(conn).setup()  # type: ignore[arg-type]
        conn.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA agent_state TO {APP_ROLE}"
        )
