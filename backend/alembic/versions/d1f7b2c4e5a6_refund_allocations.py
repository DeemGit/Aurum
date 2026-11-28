"""refund_allocations for multi-expense refunds

Revision ID: d1f7b2c4e5a6
Revises: c9e6a1b3d4f5
Create Date: 2026-11-28 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d1f7b2c4e5a6"
down_revision: Union[str, None] = "c9e6a1b3d4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "refund_allocations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("refund_transaction_id", sa.Integer(), nullable=False),
        sa.Column("expense_transaction_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.ForeignKeyConstraint(["refund_transaction_id"], ["transactions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["expense_transaction_id"], ["transactions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "refund_transaction_id",
            "expense_transaction_id",
            name="uq_refund_allocations_refund_expense",
        ),
    )
    op.create_index("ix_refund_allocations_refund", "refund_allocations", ["refund_transaction_id"])
    op.create_index("ix_refund_allocations_expense", "refund_allocations", ["expense_transaction_id"])

    # One allocation per legacy refund FK (amount = full refund; surplus rules are new).
    op.execute(
        """
        INSERT INTO refund_allocations (refund_transaction_id, expense_transaction_id, amount)
        SELECT id, refund_of_transaction_id, amount
        FROM transactions
        WHERE type = 'refund' AND refund_of_transaction_id IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_index("ix_refund_allocations_expense", table_name="refund_allocations")
    op.drop_index("ix_refund_allocations_refund", table_name="refund_allocations")
    op.drop_table("refund_allocations")
