"""A single money movement: income, expense, transfer between accounts, or refund."""
from datetime import date as date_
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, Enum, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.enums import TransactionType
from app.models.mixins import TimestampMixin
from app.models.tag import transaction_tags


class Transaction(Base, TimestampMixin):
    __tablename__ = "transactions"
    __table_args__ = (
        Index(
            "uq_transactions_account_import_hash",
            "account_id",
            "import_hash",
            unique=True,
            postgresql_where=text("import_hash IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    # Destination account for TRANSFER-type rows only.
    transfer_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    # Original expense for REFUND-type rows only.
    refund_of_transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), nullable=True
    )

    type: Mapped[TransactionType] = mapped_column(
        Enum(TransactionType, name="transaction_type", native_enum=False, length=10), nullable=False
    )
    # Always stored positive; `type` carries the sign/direction.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    # Destination-leg amount for transfers (currency of transfer_account).
    transfer_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    # Fee charged on the source account for a transfer; excluded from income/expense totals.
    fee_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    merchant: Mapped[str | None] = mapped_column(String(150), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    date: Mapped[date_] = mapped_column(Date, nullable=False)
    # Precise operation time; `date` stays the calendar day used by filters/reports.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Bank statement row fingerprint for re-import dedupe (NULL for manual entries).
    # Transfers that absorbed two import legs keep both digests in transaction_import_hashes;
    # this column still mirrors the source (expense) leg for API/backward compatibility.
    import_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Bulk-import batch this row was created in (NULL for manual entries).
    import_log_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_logs.id", ondelete="SET NULL"), nullable=True
    )
    cashback_category_id: Mapped[int | None] = mapped_column(
        ForeignKey("cashback_categories.id", ondelete="SET NULL"), nullable=True
    )
    # Manual cashback adjustment (refund may be negative per bank policy).
    cashback_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    # Marks an income row as a bank cashback credit for the cashback report.
    is_cashback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    account: Mapped["Account"] = relationship(back_populates="transactions", foreign_keys=[account_id])
    transfer_account: Mapped["Account | None"] = relationship(foreign_keys=[transfer_account_id])
    category: Mapped["Category | None"] = relationship(back_populates="transactions")
    refund_of: Mapped["Transaction | None"] = relationship(
        remote_side=[id], foreign_keys=[refund_of_transaction_id]
    )
    # How this refund's amount is split across one or more original expenses.
    refund_allocations: Mapped[list["RefundAllocation"]] = relationship(
        back_populates="refund",
        cascade="all, delete-orphan",
        foreign_keys="RefundAllocation.refund_transaction_id",
        order_by="RefundAllocation.id",
    )
    cashback_category: Mapped["CashbackCategory | None"] = relationship()
    tags: Mapped[list["Tag"]] = relationship(secondary=transaction_tags, back_populates="transactions")
    splits: Mapped[list["TransactionSplit"]] = relationship(
        back_populates="transaction", cascade="all, delete-orphan", order_by="TransactionSplit.id"
    )
    import_hashes: Mapped[list["TransactionImportHash"]] = relationship(
        back_populates="transaction", cascade="all, delete-orphan"
    )
    import_log: Mapped["ImportLog | None"] = relationship(back_populates="transactions")
    merge_archive: Mapped["TransferMergeArchive | None"] = relationship(
        back_populates="transfer", uselist=False
    )

    @property
    def has_merge_archive(self) -> bool:
        """True when this transfer was produced by merge and legs can be restored."""
        return self.merge_archive is not None

    @property
    def refund_unallocated(self) -> Decimal | None:
        """Refund amount not tied to purchases — reports treat this as income."""
        if self.type != TransactionType.REFUND:
            return None
        allocated = sum((row.amount for row in self.refund_allocations), Decimal("0"))
        return self.amount - allocated


class TransferMergeArchive(Base):
    """Snapshot of expense+income legs removed by merge-transfer.

    On DELETE of the resulting transfer the legs are restored from these
    JSON payloads and this row is removed. ON DELETE RESTRICT keeps the DB
    from silently dropping the archive with the transfer.
    """

    __tablename__ = "transfer_merge_archives"

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(
        ForeignKey("transactions.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    expense_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    income_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)

    transfer: Mapped["Transaction"] = relationship(back_populates="merge_archive")


class ImportLog(Base):
    """One bulk-import session (CSV / GPB HTML / Alfa HTML / …).

    Newly inserted transactions from that call share this row's id so the UI
    can show and search by import number.
    """

    __tablename__ = "import_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)

    transactions: Mapped[list["Transaction"]] = relationship(back_populates="import_log")


class TransactionImportHash(Base):
    """One statement-row fingerprint owned by a transaction.

    Ordinary imports store a single row (account_id of the imported line).
    After merge-transfer both legs' digests stay here so re-import of either
    side still skips as a duplicate.
    """

    __tablename__ = "transaction_import_hashes"
    __table_args__ = (
        UniqueConstraint("account_id", "import_hash", name="uq_transaction_import_hashes_account_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False)
    # Account of the original statement row (source or dest leg), not always Transaction.account_id.
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    import_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    transaction: Mapped["Transaction"] = relationship(back_populates="import_hashes")


class TransactionSplit(Base):
    """One category's slice of a transaction whose amount is divided across
    several categories (one receipt, several kinds of goods) — an
    alternative to Transaction.category_id, not an addition to it: a split
    transaction has category_id=NULL and two or more of these instead, and
    their amounts must add up to the parent's amount exactly (see
    schemas/transaction.py's split_rule_violation).

    category_id is nullable + SET NULL, same as Transaction.category_id
    itself — deleting a category must not break *reading* a split that used
    to point at it, only creating/editing one requires a live category (see
    routes/transactions.py, and the same lesson already applied to
    transfer_account_id)."""

    __tablename__ = "transaction_splits"

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)

    transaction: Mapped["Transaction"] = relationship(back_populates="splits")
    category: Mapped["Category | None"] = relationship()


class RefundAllocation(Base):
    """One expense's slice of a refund — a refund may cover several purchases.

    Sum of allocations for a refund must be ≤ refund.amount (surplus counts as
    income in reports). Each allocation must be ≤ that expense's remaining
    refundable balance.
    """

    __tablename__ = "refund_allocations"
    __table_args__ = (
        UniqueConstraint(
            "refund_transaction_id",
            "expense_transaction_id",
            name="uq_refund_allocations_refund_expense",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    refund_transaction_id: Mapped[int] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False
    )
    expense_transaction_id: Mapped[int] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    refund: Mapped["Transaction"] = relationship(
        back_populates="refund_allocations",
        foreign_keys=[refund_transaction_id],
    )
    expense: Mapped["Transaction"] = relationship(foreign_keys=[expense_transaction_id])
