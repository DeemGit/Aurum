"""Month-by-month income vs. expense — the multi-month view neither the
Dashboard (locked to one month) nor Reports (one category at a time, or a
category ranking) answers on its own. Transfers between the user's own
accounts are excluded from both totals, same as the Dashboard breakdown.

Refunds: allocated portion → refunds_received (refund.date month);
unallocated surplus → income (same month). Spent attribution to purchase
months is handled on the dashboard, not here.
"""
from collections import defaultdict
from datetime import date as date_
from decimal import Decimal

from sqlalchemy import extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.enums import TransactionType
from app.models.transaction import Transaction
from app.schemas.cash_flow import CashFlowPoint, CashFlowResponse


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


async def get_cash_flow(
    session: AsyncSession, start_date: date_ | None, end_date: date_ | None
) -> CashFlowResponse:
    bounds_stmt = select(func.min(Transaction.date), func.max(Transaction.date)).where(
        Transaction.type.in_((TransactionType.INCOME, TransactionType.EXPENSE, TransactionType.REFUND))
    )
    if start_date:
        bounds_stmt = bounds_stmt.where(Transaction.date >= start_date)
    if end_date:
        bounds_stmt = bounds_stmt.where(Transaction.date <= end_date)
    min_date, max_date = (await session.execute(bounds_stmt)).one()

    effective_start = start_date or min_date
    effective_end = end_date or max_date

    empty = CashFlowResponse(
        start_date=effective_start,
        end_date=effective_end,
        points=[],
        total_income=Decimal("0"),
        total_expense=Decimal("0"),
        total_refunds_received=Decimal("0"),
        total_net=Decimal("0"),
    )
    if effective_start is None or effective_end is None:
        return empty

    rows_stmt = (
        select(
            extract("year", Transaction.date).label("year"),
            extract("month", Transaction.date).label("month"),
            Transaction.type,
            func.sum(Transaction.amount).label("amount"),
        )
        .where(
            Transaction.type.in_((TransactionType.INCOME, TransactionType.EXPENSE)),
            Transaction.date >= effective_start,
            Transaction.date <= effective_end,
        )
        .group_by("year", "month", Transaction.type)
    )
    rows = (await session.execute(rows_stmt)).all()

    by_month: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(dict)
    for year, month, tx_type, amount in rows:
        key = (int(year), int(month))
        if tx_type == TransactionType.INCOME:
            by_month[key]["income"] = amount
        else:
            by_month[key]["expense"] = amount

    refund_stmt = (
        select(Transaction)
        .options(selectinload(Transaction.refund_allocations))
        .where(
            Transaction.type == TransactionType.REFUND,
            Transaction.date >= effective_start,
            Transaction.date <= effective_end,
        )
    )
    for refund in (await session.execute(refund_stmt)).scalars().all():
        key = (refund.date.year, refund.date.month)
        allocated = sum((a.amount for a in refund.refund_allocations), Decimal("0"))
        surplus = refund.amount - allocated
        if allocated:
            by_month[key]["refunds"] = by_month[key].get("refunds", Decimal("0")) + allocated
        if surplus > 0:
            by_month[key]["income"] = by_month[key].get("income", Decimal("0")) + surplus

    points: list[CashFlowPoint] = []
    year, month = effective_start.year, effective_start.month
    while (year, month) <= (effective_end.year, effective_end.month):
        totals = by_month.get((year, month), {})
        income = totals.get("income", Decimal("0"))
        expense = totals.get("expense", Decimal("0"))
        refunds_received = totals.get("refunds", Decimal("0"))
        points.append(
            CashFlowPoint(
                year=year,
                month=month,
                income=income,
                expense=expense,
                refunds_received=refunds_received,
                net=income - expense + refunds_received,
            )
        )
        year, month = _next_month(year, month)

    total_income = sum((p.income for p in points), Decimal("0"))
    total_expense = sum((p.expense for p in points), Decimal("0"))
    total_refunds = sum((p.refunds_received for p in points), Decimal("0"))

    return CashFlowResponse(
        start_date=effective_start,
        end_date=effective_end,
        points=points,
        total_income=total_income,
        total_expense=total_expense,
        total_refunds_received=total_refunds,
        total_net=total_income - total_expense + total_refunds,
    )
