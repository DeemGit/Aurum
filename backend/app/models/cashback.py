"""Bank cashback gradations — separate from expense/income Category rows,
because a bank's "Active leisure" bucket is not the same taxonomy the user
uses for spending reports.

Each row is one bank offer for one account in one calendar month (name + %).
"""
from decimal import Decimal

from sqlalchemy import ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class CashbackCategory(Base):
    __tablename__ = "cashback_categories"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "year",
            "month",
            "name",
            name="uq_cashback_categories_account_month_name",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    percent: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False, default=Decimal("0"))

    account: Mapped["Account"] = relationship()

    @property
    def account_name(self) -> str | None:
        return self.account.name if self.account is not None else None
