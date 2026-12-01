"""Month-scoped cashback categories with percent; drop account_cashback_rates

Revision ID: e2a8c4f6b1d0
Revises: d1f7b2c4e5a6
Create Date: 2026-12-01 10:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e2a8c4f6b1d0"
down_revision: Union[str, None] = "d1f7b2c4e5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("cashback_categories", sa.Column("year", sa.Integer(), nullable=True))
    op.add_column("cashback_categories", sa.Column("month", sa.Integer(), nullable=True))
    op.add_column(
        "cashback_categories",
        sa.Column("percent", sa.Numeric(6, 3), nullable=True),
    )
    # Must drop before backfill clones the same name into another month.
    op.drop_constraint("uq_cashback_categories_account_name", "cashback_categories", type_="unique")

    conn = op.get_bind()

    # Rates ordered by id so the first month seen "claims" the original category row.
    rates = conn.execute(
        sa.text(
            """
            SELECT id, account_id, year, month, cashback_category_id, percent
            FROM account_cashback_rates
            ORDER BY cashback_category_id, id
            """
        )
    ).mappings().all()

    claimed: set[int] = set()
    for rate in rates:
        cat_id = int(rate["cashback_category_id"])
        year = int(rate["year"])
        month = int(rate["month"])
        percent = rate["percent"]
        account_id = int(rate["account_id"])

        if cat_id not in claimed:
            conn.execute(
                sa.text(
                    """
                    UPDATE cashback_categories
                    SET year = :year, month = :month, percent = :percent
                    WHERE id = :id
                    """
                ),
                {"year": year, "month": month, "percent": percent, "id": cat_id},
            )
            claimed.add(cat_id)
            continue

        # Same category used in another month → clone and re-point that month's txns.
        src = conn.execute(
            sa.text(
                "SELECT account_id, name, color FROM cashback_categories WHERE id = :id"
            ),
            {"id": cat_id},
        ).mappings().one()
        new_id = conn.execute(
            sa.text(
                """
                INSERT INTO cashback_categories (account_id, name, color, year, month, percent)
                VALUES (:account_id, :name, :color, :year, :month, :percent)
                RETURNING id
                """
            ),
            {
                "account_id": src["account_id"],
                "name": src["name"],
                "color": src["color"],
                "year": year,
                "month": month,
                "percent": percent,
            },
        ).scalar_one()
        conn.execute(
            sa.text(
                """
                UPDATE transactions
                SET cashback_category_id = :new_id
                WHERE cashback_category_id = :old_id
                  AND account_id = :account_id
                  AND EXTRACT(YEAR FROM date) = :year
                  AND EXTRACT(MONTH FROM date) = :month
                """
            ),
            {
                "new_id": new_id,
                "old_id": cat_id,
                "account_id": account_id,
                "year": year,
                "month": month,
            },
        )

    # Orphans with no rates: drop if unused, else stamp a placeholder month.
    orphans = conn.execute(
        sa.text(
            """
            SELECT c.id
            FROM cashback_categories c
            WHERE c.year IS NULL
            """
        )
    ).scalars().all()
    for orphan_id in orphans:
        used = conn.execute(
            sa.text(
                "SELECT 1 FROM transactions WHERE cashback_category_id = :id LIMIT 1"
            ),
            {"id": orphan_id},
        ).first()
        if used is None:
            conn.execute(
                sa.text("DELETE FROM cashback_categories WHERE id = :id"),
                {"id": orphan_id},
            )
        else:
            conn.execute(
                sa.text(
                    """
                    UPDATE cashback_categories
                    SET year = EXTRACT(YEAR FROM CURRENT_DATE)::int,
                        month = EXTRACT(MONTH FROM CURRENT_DATE)::int,
                        percent = 0
                    WHERE id = :id
                    """
                ),
                {"id": orphan_id},
            )

    op.alter_column("cashback_categories", "year", nullable=False)
    op.alter_column("cashback_categories", "month", nullable=False)
    op.alter_column("cashback_categories", "percent", nullable=False, server_default="0")

    op.create_unique_constraint(
        "uq_cashback_categories_account_month_name",
        "cashback_categories",
        ["account_id", "year", "month", "name"],
    )

    op.drop_table("account_cashback_rates")


def downgrade() -> None:
    op.create_table(
        "account_cashback_rates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column(
            "cashback_category_id",
            sa.Integer(),
            sa.ForeignKey("cashback_categories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("percent", sa.Numeric(6, 3), nullable=False),
        sa.UniqueConstraint(
            "account_id",
            "year",
            "month",
            "cashback_category_id",
            name="uq_account_cashback_rate_month",
        ),
    )

    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, account_id, year, month, percent FROM cashback_categories"
        )
    ).mappings().all()
    for row in rows:
        conn.execute(
            sa.text(
                """
                INSERT INTO account_cashback_rates
                    (account_id, year, month, cashback_category_id, percent)
                VALUES (:account_id, :year, :month, :cat_id, :percent)
                """
            ),
            {
                "account_id": row["account_id"],
                "year": row["year"],
                "month": row["month"],
                "cat_id": row["id"],
                "percent": row["percent"],
            },
        )

    op.drop_constraint(
        "uq_cashback_categories_account_month_name", "cashback_categories", type_="unique"
    )
    op.create_unique_constraint(
        "uq_cashback_categories_account_name",
        "cashback_categories",
        ["account_id", "name"],
    )
    op.drop_column("cashback_categories", "percent")
    op.drop_column("cashback_categories", "month")
    op.drop_column("cashback_categories", "year")
