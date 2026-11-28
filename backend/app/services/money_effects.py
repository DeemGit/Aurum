"""How a transaction changes account balances and spending attribution.

Kept in one place so account_service, net_worth, insights, and reports cannot
drift on transfer fees / dual amounts / refunds.
"""
from collections import defaultdict
from datetime import date as date_
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.enums import TransactionType
from app.models.tag import Tag
from app.models.transaction import RefundAllocation, Transaction


def apply_balance_delta(
    balances: dict[int, Decimal],
    *,
    tx_type: TransactionType,
    amount: Decimal,
    transfer_amount: Decimal | None,
    fee_amount: Decimal | None,
    account_id: int,
    transfer_account_id: int | None,
) -> None:
    fee = fee_amount or Decimal("0")
    if tx_type == TransactionType.INCOME:
        balances[account_id] += amount
    elif tx_type == TransactionType.EXPENSE:
        balances[account_id] -= amount
    elif tx_type == TransactionType.REFUND:
        balances[account_id] += amount
    elif tx_type == TransactionType.TRANSFER:
        balances[account_id] -= amount + fee
        if transfer_account_id is not None:
            balances[transfer_account_id] += transfer_amount if transfer_amount is not None else amount


def cash_delta_for_accounts(
    *,
    tx_type: TransactionType,
    amount: Decimal,
    transfer_amount: Decimal | None,
    fee_amount: Decimal | None,
    account_id: int,
    transfer_account_id: int | None,
    cash_account_ids: set[int],
) -> Decimal:
    """Net change to the cash slice of net worth for one transaction."""
    fee = fee_amount or Decimal("0")
    delta = Decimal("0")
    if tx_type == TransactionType.INCOME and account_id in cash_account_ids:
        delta += amount
    elif tx_type == TransactionType.EXPENSE and account_id in cash_account_ids:
        delta -= amount
    elif tx_type == TransactionType.REFUND and account_id in cash_account_ids:
        delta += amount
    elif tx_type == TransactionType.TRANSFER:
        if account_id in cash_account_ids:
            delta -= amount + fee
        if transfer_account_id in cash_account_ids:
            delta += transfer_amount if transfer_amount is not None else amount
    return delta


async def refund_amounts_by_original_expense_date(
    session: AsyncSession,
) -> dict[int, list[tuple[date_, Decimal]]]:
    """expense_id -> list of (expense.date, allocation.amount) for attribution.

    Spending reports attribute allocated refund slices to the *purchase* month.
    """
    stmt = select(RefundAllocation).options(selectinload(RefundAllocation.expense))
    rows = list((await session.execute(stmt)).scalars().all())
    by_expense: dict[int, list[tuple[date_, Decimal]]] = defaultdict(list)
    for alloc in rows:
        expense = alloc.expense
        if expense is None:
            continue
        by_expense[expense.id].append((expense.date, alloc.amount))
    return by_expense


async def refund_total_for_expense_ids(
    session: AsyncSession,
    expense_ids: set[int],
    *,
    exclude_tag_ids: list[int] | None = None,
) -> dict[int, Decimal]:
    if not expense_ids:
        return {}
    stmt = (
        select(RefundAllocation.expense_transaction_id, RefundAllocation.amount, RefundAllocation.refund_transaction_id)
        .where(RefundAllocation.expense_transaction_id.in_(expense_ids))
    )
    rows = (await session.execute(stmt)).all()
    if exclude_tag_ids:
        refund_ids = {refund_id for _, _, refund_id in rows}
        if refund_ids:
            tagged = (
                await session.execute(
                    select(Transaction.id).where(
                        Transaction.id.in_(refund_ids),
                        Transaction.tags.any(Tag.id.in_(exclude_tag_ids)),
                    )
                )
            ).scalars().all()
            excluded_refunds = set(tagged)
        else:
            excluded_refunds = set()
    else:
        excluded_refunds = set()

    totals: dict[int, Decimal] = defaultdict(Decimal)
    for expense_id, amount, refund_id in rows:
        if refund_id in excluded_refunds:
            continue
        totals[expense_id] += amount
    return totals


async def refund_surplus_by_refund_date(
    session: AsyncSession,
    *,
    start: date_ | None = None,
    end: date_ | None = None,
    exclude_tag_ids: list[int] | None = None,
) -> dict[tuple[int, int], Decimal]:
    """(year, month) -> sum of unallocated refund surplus (counts as income)."""
    stmt = (
        select(Transaction)
        .options(selectinload(Transaction.refund_allocations))
        .where(Transaction.type == TransactionType.REFUND)
    )
    if start is not None:
        stmt = stmt.where(Transaction.date >= start)
    if end is not None:
        stmt = stmt.where(Transaction.date <= end)
    if exclude_tag_ids:
        stmt = stmt.where(~Transaction.tags.any(Tag.id.in_(exclude_tag_ids)))
    by_month: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for refund in (await session.execute(stmt)).scalars().all():
        surplus = refund.refund_unallocated or Decimal("0")
        if surplus <= 0:
            continue
        by_month[(refund.date.year, refund.date.month)] += surplus
    return by_month


async def allocated_refunds_for_expense_month(
    session: AsyncSession,
    *,
    start: date_,
    end: date_,
    exclude_tag_ids: list[int] | None = None,
) -> Decimal:
    """Sum of allocation amounts whose expense.date falls in [start, end]."""
    expense_ids_stmt = select(Transaction.id).where(
        Transaction.type == TransactionType.EXPENSE,
        Transaction.date >= start,
        Transaction.date <= end,
    )
    if exclude_tag_ids:
        expense_ids_stmt = expense_ids_stmt.where(~Transaction.tags.any(Tag.id.in_(exclude_tag_ids)))

    stmt = select(RefundAllocation).where(
        RefundAllocation.expense_transaction_id.in_(expense_ids_stmt)
    )
    allocs = list((await session.execute(stmt)).scalars().all())
    if not allocs:
        return Decimal("0")
    if exclude_tag_ids:
        refund_ids = {a.refund_transaction_id for a in allocs}
        tagged = set(
            (
                await session.execute(
                    select(Transaction.id).where(
                        Transaction.id.in_(refund_ids),
                        Transaction.tags.any(Tag.id.in_(exclude_tag_ids)),
                    )
                )
            ).scalars().all()
        )
        allocs = [a for a in allocs if a.refund_transaction_id not in tagged]
    return sum((a.amount for a in allocs), Decimal("0"))
