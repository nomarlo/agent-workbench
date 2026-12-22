"""payments table"""

import sqlalchemy as sa
from alembic import op

revision = "0001_payments"
down_revision = None


def upgrade():
    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("charge_ref", sa.String(64), nullable=False),
    )


def downgrade():
    op.drop_table("payments")
