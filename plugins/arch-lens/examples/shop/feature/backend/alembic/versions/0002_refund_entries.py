"""refund entries, and the payment's gateway reference"""

import sqlalchemy as sa
from alembic import op

revision = "0002_refund_entries"
down_revision = "0001_payments"

ENTRIES = "refund_entries"


def upgrade():
    op.alter_column("payments", "charge_ref", new_column_name="gateway_ref")
    op.add_column("payments", sa.Column("refunded_cents", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        ENTRIES,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("gateway_ref", sa.String(64), nullable=False, unique=True),
        sa.Column("reason", sa.String(200)),
        sa.Column("settled", sa.Boolean(), nullable=False),
    )
    _index_open_entries()


def _index_open_entries():
    op.create_index("ix_refund_entries_open", ENTRIES, ["gateway_ref"], postgresql_where=sa.text("NOT settled"))


def downgrade():
    op.drop_table(ENTRIES)
    op.drop_column("payments", "refunded_cents")
    op.alter_column("payments", "gateway_ref", new_column_name="charge_ref")
