"""Initial schema: cases, money rules, policy index, audit, evals and the mock provider."""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = (Path(__file__).parent / "0001_initial.sql").read_text(encoding="utf-8")
    # The raw driver runs a multi-statement script and does not treat "%" or ":" as parameters.
    op.get_bind().connection.driver_connection.execute(sql)


def downgrade() -> None:
    op.get_bind().connection.driver_connection.execute(
        "DROP SCHEMA IF EXISTS paykart, agent_state, app CASCADE;"
    )
