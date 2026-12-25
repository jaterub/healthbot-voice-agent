"""E1 schema: contracts v2 plus the console annex"""
from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Straight to the driver: the file has its own "%" and ":" characters.
    sql = Path(__file__).parents[1] / "sql" / "0001_schema.sql"
    op.get_bind().connection.cursor().execute(sql.read_text(encoding="utf-8"))


def downgrade() -> None:
    # The roles stay: another database on the same server may use them.
    op.execute("DROP SCHEMA IF EXISTS demo CASCADE")
    op.execute("DROP SCHEMA hb CASCADE")
