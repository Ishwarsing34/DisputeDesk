"""Visitor demos: a private, temporary customer for each visitor, deleted after a while."""

from pathlib import Path

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = (Path(__file__).parent / "0002_visitor_demos.sql").read_text(encoding="utf-8")
    op.get_bind().connection.driver_connection.execute(sql)


def downgrade() -> None:
    op.get_bind().connection.driver_connection.execute(
        "DROP FUNCTION app.delete_old_visitors(integer); ALTER TABLE app.customers DROP COLUMN visitor_since;"
    )
