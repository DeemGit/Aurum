"""Month-scoped cashback categories (name + % per account/month) and the
expected vs actual cashback report.
"""
import calendar
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_FLOOR

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.account import Account
from app.models.cashback import CashbackCategory
from app.models.enums import AccountType, CashbackRounding, TransactionType
from app.models.transaction import Transaction
from app.schemas.cashback import (
    CashbackCategoriesCopy,
    CashbackCategoryCreate,
    CashbackCategoryUpdate,
    CashbackReport,
    CashbackReportLine,
)


def _reject_cash_account(account: Account) -> None:
    if account.type == AccountType.CASH:
        raise HTTPException(status_code=400, detail="Cash accounts do not support cashback rates")


def _unique_name_conflict(exc: BaseException) -> bool:
    return "uq_cashback_categories_account_month_name" in str(exc)


def compute_cashback_amount(
    amount: Decimal, percent: Decimal, rounding: CashbackRounding
) -> Decimal:
    """Auto cashback is always a whole number; callers may later override to cents."""
    if percent <= 0 or amount <= 0:
        return Decimal("0")
    if rounding == CashbackRounding.BASE_100:
        hundreds = (amount / Decimal("100")).to_integral_value(rounding=ROUND_FLOOR)
        raw = hundreds * percent
    else:
        # percent_floor (default): floor(amount * percent / 100)
        raw = amount * percent / Decimal("100")
    return raw.to_integral_value(rounding=ROUND_FLOOR)


async def resolve_expense_cashback_amount(
    session: AsyncSession,
    *,
    account_id: int,
    cashback_category_id: int | None,
    amount: Decimal,
    tx_date: date,
    explicit_amount: Decimal | None,
    amount_provided: bool,
) -> Decimal | None:
    """If the client sent cashback_amount, keep it. Otherwise derive from the category %."""
    if amount_provided:
        return explicit_amount
    if cashback_category_id is None:
        return None
    account = await session.get(Account, account_id)
    if account is None or account.type == AccountType.CASH:
        return Decimal("0")
    category = await session.get(CashbackCategory, cashback_category_id)
    if (
        category is None
        or category.account_id != account_id
        or category.year != tx_date.year
        or category.month != tx_date.month
    ):
        return Decimal("0")
    return compute_cashback_amount(amount, category.percent, account.cashback_rounding)


async def _load_category(session: AsyncSession, category_id: int) -> CashbackCategory:
    result = await session.execute(
        select(CashbackCategory)
        .options(selectinload(CashbackCategory.account))
        .where(CashbackCategory.id == category_id)
    )
    category = result.scalar_one_or_none()
    if category is None:
        raise HTTPException(status_code=404, detail="Cashback category not found")
    return category


async def list_cashback_categories(
    session: AsyncSession,
    *,
    account_id: int | None = None,
    year: int | None = None,
    month: int | None = None,
) -> list[CashbackCategory]:
    stmt = (
        select(CashbackCategory)
        .options(selectinload(CashbackCategory.account))
        .order_by(
            CashbackCategory.account_id,
            CashbackCategory.year,
            CashbackCategory.month,
            CashbackCategory.name,
        )
    )
    if account_id is not None:
        stmt = stmt.where(CashbackCategory.account_id == account_id)
    if year is not None:
        stmt = stmt.where(CashbackCategory.year == year)
    if month is not None:
        stmt = stmt.where(CashbackCategory.month == month)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def create_cashback_category(session: AsyncSession, payload: CashbackCategoryCreate) -> CashbackCategory:
    account = await session.get(Account, payload.account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    _reject_cash_account(account)
    category = CashbackCategory(**payload.model_dump())
    session.add(category)
    try:
        await session.commit()
    except Exception as exc:
        await session.rollback()
        if _unique_name_conflict(exc):
            raise HTTPException(
                status_code=409,
                detail="Cashback category name already exists on this account for that month",
            ) from exc
        raise
    return await _load_category(session, category.id)


async def update_cashback_category(
    session: AsyncSession, category_id: int, payload: CashbackCategoryUpdate
) -> CashbackCategory:
    category = await session.get(CashbackCategory, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Cashback category not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(category, field, value)
    try:
        await session.commit()
    except Exception as exc:
        await session.rollback()
        if _unique_name_conflict(exc):
            raise HTTPException(
                status_code=409,
                detail="Cashback category name already exists on this account for that month",
            ) from exc
        raise
    return await _load_category(session, category_id)


async def delete_cashback_category(session: AsyncSession, category_id: int) -> None:
    category = await session.get(CashbackCategory, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Cashback category not found")
    await session.delete(category)
    await session.commit()


async def ensure_cashback_category_for_account(
    session: AsyncSession,
    *,
    cashback_category_id: int | None,
    account_id: int,
    tx_date: date,
) -> None:
    """Reject a cashback category that belongs to another account or month."""
    if cashback_category_id is None:
        return
    category = await session.get(CashbackCategory, cashback_category_id)
    if category is None:
        raise HTTPException(status_code=400, detail="cashback_category_id not found")
    if category.account_id != account_id:
        raise HTTPException(
            status_code=400, detail="cashback_category_id must belong to the transaction account"
        )
    if category.year != tx_date.year or category.month != tx_date.month:
        raise HTTPException(
            status_code=400,
            detail="cashback_category_id must belong to the transaction month",
        )


async def copy_cashback_categories(
    session: AsyncSession, payload: CashbackCategoriesCopy
) -> list[CashbackCategory]:
    account = await session.get(Account, payload.account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    _reject_cash_account(account)

    if payload.from_year == payload.to_year and payload.from_month == payload.to_month:
        raise HTTPException(status_code=400, detail="from and to month must differ")

    source = await list_cashback_categories(
        session,
        account_id=payload.account_id,
        year=payload.from_year,
        month=payload.from_month,
    )
    # Replace any existing offers in the target month.
    existing_target = await list_cashback_categories(
        session,
        account_id=payload.account_id,
        year=payload.to_year,
        month=payload.to_month,
    )
    for row in existing_target:
        await session.delete(row)
    await session.flush()

    for src in source:
        session.add(
            CashbackCategory(
                account_id=payload.account_id,
                name=src.name,
                color=src.color,
                year=payload.to_year,
                month=payload.to_month,
                percent=src.percent,
            )
        )
    await session.commit()
    return await list_cashback_categories(
        session,
        account_id=payload.account_id,
        year=payload.to_year,
        month=payload.to_month,
    )


async def get_cashback_report(
    session: AsyncSession, *, year: int, month: int, account_id: int | None
) -> CashbackReport:
    start, end = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    expenses_stmt = select(Transaction).where(
        Transaction.type == TransactionType.EXPENSE,
        Transaction.cashback_category_id.is_not(None),
        Transaction.date >= start,
        Transaction.date <= end,
    )
    if account_id is not None:
        expenses_stmt = expenses_stmt.where(Transaction.account_id == account_id)
    expenses = list((await session.execute(expenses_stmt)).scalars().all())

    # Expected uses the stored per-expense cashback_amount (auto or manual),
    # not a live recompute — so hand edits show up in the report.
    expected_by_cat: dict[int | None, Decimal] = defaultdict(Decimal)
    for expense in expenses:
        expected_by_cat[expense.cashback_category_id] += expense.cashback_amount or Decimal("0")

    income_stmt = select(Transaction).where(
        Transaction.type == TransactionType.INCOME,
        Transaction.is_cashback.is_(True),
        Transaction.date >= start,
        Transaction.date <= end,
    )
    refund_stmt = select(Transaction).where(
        Transaction.type == TransactionType.REFUND,
        Transaction.cashback_amount.is_not(None),
        Transaction.date >= start,
        Transaction.date <= end,
    )
    if account_id is not None:
        income_stmt = income_stmt.where(Transaction.account_id == account_id)
        refund_stmt = refund_stmt.where(Transaction.account_id == account_id)

    actual_by_cat: dict[int | None, Decimal] = defaultdict(Decimal)
    refund_adj_by_cat: dict[int | None, Decimal] = defaultdict(Decimal)

    for income in (await session.execute(income_stmt)).scalars().all():
        actual_by_cat[None] += income.amount
    for refund in (await session.execute(refund_stmt)).scalars().all():
        amount = refund.cashback_amount or Decimal("0")
        refund_adj_by_cat[refund.cashback_category_id] += amount
        actual_by_cat[refund.cashback_category_id] += amount

    categories = {
        c.id: c for c in (await session.execute(select(CashbackCategory))).scalars().all()
    }
    cat_ids = set(expected_by_cat) | set(actual_by_cat) | set(refund_adj_by_cat)
    lines: list[CashbackReportLine] = []
    for cat_id in sorted(cat_ids, key=lambda value: (value is None, value or 0)):
        cat = categories.get(cat_id) if cat_id is not None else None
        lines.append(
            CashbackReportLine(
                cashback_category_id=cat_id,
                cashback_category_name=cat.name if cat else None,
                expected_amount=expected_by_cat.get(cat_id, Decimal("0")),
                actual_amount=actual_by_cat.get(cat_id, Decimal("0")),
                refund_adjustment=refund_adj_by_cat.get(cat_id, Decimal("0")),
            )
        )

    return CashbackReport(
        account_id=account_id,
        year=year,
        month=month,
        expected_total=sum((line.expected_amount for line in lines), Decimal("0")),
        actual_total=sum((line.actual_amount for line in lines), Decimal("0")),
        refund_adjustment_total=sum((line.refund_adjustment for line in lines), Decimal("0")),
        lines=lines,
    )
