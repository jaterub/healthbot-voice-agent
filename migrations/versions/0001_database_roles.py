"""database roles

The patient agent and the staff console never share permissions. Tables created
in later migrations grant each role only what it needs; nothing is granted here.
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Roles belong to the whole server, not to one database: they may exist already.
    for role in ("agent_api", "staff_api"):
        op.execute(f"""
            DO $$ BEGIN
                CREATE ROLE {role} NOLOGIN;
            EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
            END $$
        """)


def downgrade() -> None:
    # Kept on purpose: another database on the same server may use them.
    pass
