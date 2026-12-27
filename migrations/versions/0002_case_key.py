"""a callback repeated with another phone is a new case, not a silent duplicate"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE hb.staff_case DROP CONSTRAINT staff_case_call_ref_type_reason_key")
    # The same goes for a second provisional appointment in one conversation.
    op.execute("""
        ALTER TABLE hb.staff_case ADD CONSTRAINT staff_case_same_request
        UNIQUE NULLS NOT DISTINCT (call_ref, type, reason, phone, appointment_id)
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE hb.staff_case DROP CONSTRAINT staff_case_same_request")
    op.execute("""
        ALTER TABLE hb.staff_case ADD CONSTRAINT staff_case_call_ref_type_reason_key
        UNIQUE (call_ref, type, reason)
    """)
