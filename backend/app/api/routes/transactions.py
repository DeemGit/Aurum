import re
from datetime import date as date_
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_session
from app.core.audit import log_destructive
from app.models.cashback import CashbackCategory
from app.models.category import Category
from app.models.enums import CategoryKind, TransactionType
from app.models.tag import Tag
from app.models.transaction import (
    ImportLog,
    RefundAllocation,
    Transaction,
    TransactionImportHash,
    TransactionSplit,
)
from app.schemas.transaction import (
    AlfaHtmlConvertRequest,
    AlfaHtmlConvertResult,
    GpbHtmlConvertRequest,
    GpbHtmlConvertResult,
    ImportHashAttach,
    RefundAllocationInput,
    TransactionBulkCreate,
    TransactionBulkCreateResult,
    TransactionCreate,
    TransactionPage,
    TransactionRead,
    TransactionSplitInput,
    TransactionUpdate,
    TransferMatchResponse,
    TransferMatchCandidate,
    TransferMergeRequest,
    TransferSuggestionItem,
    TransferSuggestionResponse,
    cashback_rule_violation,
    normalize_occurred_at,
    refund_rule_violation,
    split_rule_violation,
    transfer_rule_violation,
)

_IMPORT_SEARCH_RE = re.compile(r"^[iI](\d+)$")
from app.services.alfa_html_statement import convert_alfa_html_to_csv
from app.services.gpb_html_statement import convert_gpb_html_to_csv
from app.services.cashback_service import (
    ensure_cashback_category_for_account,
    resolve_expense_cashback_amount,
)
from app.services.transaction_domain import (
    TRANSFER_MATCH_WINDOW,
    attach_import_hash,
    backfill_import_hash,
    delete_transaction_with_merge_restore,
    ensure_refund_allocations,
    ensure_refund_target,
    collect_transfer_suggestions,
    find_transfer_match_candidates,
    merge_into_transfer,
    remaining_refundable_for_expense,
)

router = APIRouter(prefix="/transactions", tags=["transactions"])

_EAGER = (
    selectinload(Transaction.account),
    selectinload(Transaction.transfer_account),
    selectinload(Transaction.category),
    selectinload(Transaction.tags),
    selectinload(Transaction.cashback_category).selectinload(CashbackCategory.account),
    selectinload(Transaction.splits).selectinload(TransactionSplit.category),
    selectinload(Transaction.import_hashes),
    selectinload(Transaction.merge_archive),
    # Original expense for refund rows — list/form show its name as a link.
    selectinload(Transaction.refund_of),
    selectinload(Transaction.refund_allocations).selectinload(RefundAllocation.expense),
)


async def _resolve_tags(session: AsyncSession, tag_ids: list[int]) -> list[Tag]:
    if not tag_ids:
        return []
    result = await session.execute(select(Tag).where(Tag.id.in_(tag_ids)))
    tags = list(result.scalars().all())
    missing = set(tag_ids) - {tag.id for tag in tags}
    if missing:
        raise HTTPException(status_code=400, detail=f"Unknown tag id(s): {sorted(missing)}")
    return tags

_TYPE_TO_CATEGORY_KIND = {
    TransactionType.INCOME: CategoryKind.INCOME,
    TransactionType.EXPENSE: CategoryKind.EXPENSE,
}


async def _ensure_category_matches_type(
    session: AsyncSession, category_id: int | None, transaction_type: TransactionType
) -> Category | None:
    """A category picked for an income transaction must itself be an income
    category (and likewise for expense) — otherwise the dashboard's spending
    breakdown, which only joins EXPENSE-typed rows, would silently misclassify
    the entry. Returns the fetched category (or None for category_id=None) so
    callers that also need the row itself — _build_splits, below — don't have
    to fetch it a second time."""
    if category_id is None:
        return None
    expected_kind = _TYPE_TO_CATEGORY_KIND.get(transaction_type)
    category = await session.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=400, detail="Category not found")
    if expected_kind is not None and category.kind != expected_kind:
        raise HTTPException(
            status_code=400,
            detail=f"Category '{category.name}' is a {category.kind.value} category and cannot be used for a {transaction_type.value} transaction",
        )
    return category


async def _resolve_refund_allocation_inputs(
    session: AsyncSession,
    *,
    refund_amount: Decimal,
    allocations: list[RefundAllocationInput] | None,
    refund_of_transaction_id: int | None,
    exclude_refund_id: int | None = None,
) -> list[RefundAllocationInput]:
    """Prefer explicit allocations; else synthesize one from refund_of FK."""
    if allocations:
        return allocations
    if refund_of_transaction_id is None:
        raise HTTPException(status_code=400, detail="refund must link at least one expense")
    await ensure_refund_target(
        session,
        refund_of_transaction_id=refund_of_transaction_id,
        amount=refund_amount,
        exclude_refund_id=exclude_refund_id,
    )
    remaining = await remaining_refundable_for_expense(
        session,
        refund_of_transaction_id,
        exclude_refund_id=exclude_refund_id,
    )
    # Cap by remaining; surplus of refund.amount stays unallocated (income).
    linked = min(refund_amount, remaining) if remaining > 0 else Decimal("0")
    if linked <= 0:
        raise HTTPException(
            status_code=400,
            detail="expense has no remaining refundable amount to allocate",
        )
    return [RefundAllocationInput(expense_transaction_id=refund_of_transaction_id, amount=linked)]


async def _build_splits(
    session: AsyncSession, splits: list[TransactionSplitInput], transaction_type: TransactionType
) -> list[TransactionSplit]:
    """A split's whole point is dividing one purchase's total across the
    *subcategories of one parent* (a hypermarket receipt: part groceries ->
    Sweets, part -> Alcohol) — not across unrelated top-level categories, or
    the numbers would roll up into two different parents and the "spent X on
    Groceries, split between Sweets/Alcohol" picture the feature exists for
    falls apart. Each split may point at that parent category itself (an
    unspecified-subcategory line) or at any one of its direct children —
    enforced by requiring every split's own top-level ancestor
    (parent_id, or its own id if it has none) to agree.
    """
    top_level_ids: set[int] = set()
    for split in splits:
        category = await _ensure_category_matches_type(session, split.category_id, transaction_type)
        assert category is not None  # split.category_id is required (not Optional) on the schema
        top_level_ids.add(category.parent_id if category.parent_id is not None else category.id)
    if len(top_level_ids) > 1:
        raise HTTPException(
            status_code=400,
            detail="All split categories must be the same parent category or its direct subcategories",
        )
    return [TransactionSplit(category_id=s.category_id, amount=s.amount, note=s.note) for s in splits]


async def _load_transaction(session: AsyncSession, transaction_id: int) -> Transaction:
    refreshed = await session.execute(
        select(Transaction).options(*_EAGER).where(Transaction.id == transaction_id)
    )
    transaction = refreshed.scalar_one_or_none()
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return transaction


@router.get("", response_model=TransactionPage)
async def list_transactions(
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    # Day-of-month chips on the transactions page (1–31); empty/omitted = whole month.
    days: list[int] | None = Query(default=None),
    start_date: date_ | None = Query(default=None),
    end_date: date_ | None = Query(default=None),
    account_id: int | None = None,
    category_id: int | None = None,
    include_children: bool = Query(default=False),
    # Dashboard "Other" drill-down: expenses outside the chart's top categories
    # (ids passed as exclude_category_ids) plus uncategorized ones.
    dashboard_other: bool = Query(default=False),
    exclude_category_ids: list[int] | None = Query(default=None),
    tag_id: int | None = None,
    exclude_tag_ids: list[int] | None = Query(default=None),
    type: TransactionType | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=255),
    sort: Literal["date_desc", "amount_desc", "amount_asc"] = Query(default="date_desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> TransactionPage:
    stmt = select(Transaction).options(*_EAGER)
    count_stmt = select(func.count()).select_from(Transaction)

    if year is not None:
        stmt = stmt.where(func.extract("year", Transaction.date) == year)
        count_stmt = count_stmt.where(func.extract("year", Transaction.date) == year)
    if month is not None:
        stmt = stmt.where(func.extract("month", Transaction.date) == month)
        count_stmt = count_stmt.where(func.extract("month", Transaction.date) == month)
    if days:
        valid_days = [d for d in days if 1 <= d <= 31]
        if valid_days:
            day_filter = func.extract("day", Transaction.date).in_(valid_days)
            stmt = stmt.where(day_filter)
            count_stmt = count_stmt.where(day_filter)
    if start_date is not None:
        stmt = stmt.where(Transaction.date >= start_date)
        count_stmt = count_stmt.where(Transaction.date >= start_date)
    if end_date is not None:
        stmt = stmt.where(Transaction.date <= end_date)
        count_stmt = count_stmt.where(Transaction.date <= end_date)
    if account_id is not None:
        # Include transfers that touch the account on either leg.
        account_filter = or_(
            Transaction.account_id == account_id,
            Transaction.transfer_account_id == account_id,
        )
        stmt = stmt.where(account_filter)
        count_stmt = count_stmt.where(account_filter)
    if dashboard_other:
        # Inverse of a top-level category drill-down: not in the chart's top
        # slices (or their children), or fully uncategorized.
        blocked: set[int] = set(exclude_category_ids or [])
        if blocked:
            child_ids = (
                await session.execute(select(Category.id).where(Category.parent_id.in_(blocked)))
            ).scalars().all()
            blocked.update(child_ids)
        if blocked:
            other_filter = or_(
                # Plain uncategorized (no category, no split lines).
                and_(Transaction.category_id.is_(None), ~Transaction.splits.any()),
                # Plain expense filed outside the top chart categories.
                and_(Transaction.category_id.is_not(None), ~Transaction.category_id.in_(blocked)),
                # Split that touches at least one non-top / null category line.
                Transaction.splits.any(
                    or_(
                        TransactionSplit.category_id.is_(None),
                        ~TransactionSplit.category_id.in_(blocked),
                    )
                ),
            )
        else:
            # No top categories on the chart — Other is everything uncategorized
            # plus any categorized spend (all of it is "outside" an empty top).
            other_filter = or_(
                and_(Transaction.category_id.is_(None), ~Transaction.splits.any()),
                Transaction.category_id.is_not(None),
                Transaction.splits.any(),
            )
        stmt = stmt.where(other_filter)
        count_stmt = count_stmt.where(other_filter)
    elif category_id is not None:
        # A split transaction has category_id=NULL on the row itself — the
        # category lives on its split lines instead, so filtering by exact
        # column match alone would silently drop it from a category filter
        # it genuinely belongs to.
        category_ids = {category_id}
        if include_children:
            # Dashboard top-level rollup includes direct subcategories — same
            # scope when drilling into that slice's transactions.
            child_ids = (
                await session.execute(select(Category.id).where(Category.parent_id == category_id))
            ).scalars().all()
            category_ids.update(child_ids)
        category_filter = or_(
            Transaction.category_id.in_(category_ids),
            Transaction.splits.any(TransactionSplit.category_id.in_(category_ids)),
        )
        stmt = stmt.where(category_filter)
        count_stmt = count_stmt.where(category_filter)
    if tag_id is not None:
        stmt = stmt.where(Transaction.tags.any(Tag.id == tag_id))
        count_stmt = count_stmt.where(Transaction.tags.any(Tag.id == tag_id))
    if exclude_tag_ids:
        # Dashboard lists: drop any txn that carries at least one excluded tag.
        no_excluded = ~Transaction.tags.any(Tag.id.in_(exclude_tag_ids))
        stmt = stmt.where(no_excluded)
        count_stmt = count_stmt.where(no_excluded)
    if type is not None:
        stmt = stmt.where(Transaction.type == type)
        count_stmt = count_stmt.where(Transaction.type == type)
    if search is not None:
        # Lets the user find a transaction from any period by keyword (e.g. an
        # item bought months ago) without knowing which month to look in first —
        # matches description, merchant, and notes so any of those fields can surface it.
        # An all-digit query also matches amount truncated to whole units
        # (search "1842" → 1842.00 and 1842.12).
        # `i33` / `I33` is a dedicated import-batch lookup (no placeholder hint).
        query = search.strip()
        import_match = _IMPORT_SEARCH_RE.fullmatch(query)
        if import_match:
            import_log_id = int(import_match.group(1))
            stmt = stmt.where(Transaction.import_log_id == import_log_id)
            count_stmt = count_stmt.where(Transaction.import_log_id == import_log_id)
        else:
            pattern = f"%{query}%"
            clauses = [
                Transaction.description.ilike(pattern),
                Transaction.merchant.ilike(pattern),
                Transaction.notes.ilike(pattern),
            ]
            if query.isdigit():
                # Whole-unit amount match, plus exact transaction id so a
                # known id (e.g. refund → original purchase) finds the row.
                clauses.append(func.trunc(Transaction.amount) == Decimal(query))
                clauses.append(Transaction.id == int(query))
            search_clause = or_(*clauses)
            stmt = stmt.where(search_clause)
            count_stmt = count_stmt.where(search_clause)

    total = (await session.execute(count_stmt)).scalar_one()

    # id as a tiebreaker keeps pagination stable when many rows share a date/amount.
    if sort == "amount_desc":
        stmt = stmt.order_by(Transaction.amount.desc(), Transaction.id.desc())
    elif sort == "amount_asc":
        stmt = stmt.order_by(Transaction.amount.asc(), Transaction.id.desc())
    else:
        stmt = stmt.order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
    stmt = stmt.offset((page - 1) * page_size).limit(page_size)

    result = await session.execute(stmt)
    items = list(result.scalars().all())

    return TransactionPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/years", response_model=list[int])
async def list_transaction_years(session: AsyncSession = Depends(get_session)) -> list[int]:
    """Full range of years to offer in the year picker — from the earliest
    transaction through the current year, so a gap year with no activity
    still shows up (as zero) instead of silently disappearing from the UI."""
    bounds = await session.execute(select(func.min(Transaction.date), func.max(Transaction.date)))
    min_date, max_date = bounds.one()
    current_year = date_.today().year
    if min_date is None:
        return [current_year]
    return list(range(min_date.year, max(max_date.year, current_year) + 1))


@router.get("/import-link-candidates", response_model=list[TransactionRead])
async def list_import_link_candidates(
    account_id: int = Query(...),
    amount: Decimal = Query(..., gt=0),
    date: date_ = Query(...),
    type: Literal["expense", "income"] | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> list[Transaction]:
    """Rows an import line can be force-linked to (transfers and manual expense/income).

    Same amount, calendar date within ±TRANSFER_MATCH_WINDOW, and the account
    is either the primary or the transfer destination account. Optional ``type``
    limits candidates to that leg plus transfers (so an expense CSV row does not
    surface unrelated incomes).
    """
    window_days = TRANSFER_MATCH_WINDOW.days
    lo = date - timedelta(days=window_days)
    hi = date + timedelta(days=window_days)
    conditions = [
        Transaction.amount == amount,
        Transaction.date >= lo,
        Transaction.date <= hi,
        or_(
            Transaction.account_id == account_id,
            Transaction.transfer_account_id == account_id,
        ),
    ]
    if type == "expense":
        conditions.append(
            Transaction.type.in_([TransactionType.EXPENSE, TransactionType.TRANSFER])
        )
    elif type == "income":
        conditions.append(
            Transaction.type.in_([TransactionType.INCOME, TransactionType.TRANSFER])
        )

    rows = (
        await session.execute(select(Transaction).options(*_EAGER).where(*conditions))
    ).scalars().all()

    preferred_type = (
        TransactionType.EXPENSE
        if type == "expense"
        else TransactionType.INCOME
        if type == "income"
        else None
    )

    def _has_fingerprint_for_account(tx: Transaction) -> bool:
        for row in tx.import_hashes:
            if row.account_id == account_id:
                return True
        # Legacy column is the source-leg digest after merge; only count it when
        # this account is the primary account_id of the row.
        return tx.account_id == account_id and tx.import_hash is not None

    def _sort_key(tx: Transaction) -> tuple[int, int, int, int]:
        # Prefer manual rows still missing a fingerprint for this account, then
        # same type as the statement line, then closer dates, then stable id.
        missing_hash = 0 if not _has_fingerprint_for_account(tx) else 1
        if preferred_type is None:
            type_rank = 0 if tx.type == TransactionType.TRANSFER else 1
        else:
            type_rank = 0 if tx.type == preferred_type else 1
        delta = abs((tx.date - date).days)
        return (missing_hash, type_rank, delta, tx.id)

    ranked = sorted(rows, key=_sort_key)
    return ranked[:20]


@router.get("/transfer-suggestions", response_model=TransferSuggestionResponse)
async def list_transfer_suggestions(
    scope: Literal["import_log", "all"] = Query(...),
    import_log_id: int | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> TransferSuggestionResponse:
    """Possible expense↔income merges — same rules as the transaction card.

    scope=import_log: seed from one ImportLog (explicit id, or the latest).
    scope=all: seed from every expense/income row.
    """
    resolved_log_id: int | None = None
    if scope == "import_log":
        if import_log_id is not None:
            log = await session.get(ImportLog, import_log_id)
            if log is None:
                raise HTTPException(status_code=404, detail="Import log not found")
            resolved_log_id = log.id
        else:
            latest = (
                await session.execute(select(ImportLog).order_by(ImportLog.id.desc()).limit(1))
            ).scalar_one_or_none()
            if latest is None:
                return TransferSuggestionResponse(suggestions=[], import_log_id=None)
            resolved_log_id = latest.id
        seed_stmt = (
            select(Transaction)
            .options(*_EAGER)
            .where(
                Transaction.import_log_id == resolved_log_id,
                Transaction.type.in_((TransactionType.EXPENSE, TransactionType.INCOME)),
            )
        )
    else:
        seed_stmt = (
            select(Transaction)
            .options(*_EAGER)
            .where(Transaction.type.in_((TransactionType.EXPENSE, TransactionType.INCOME)))
        )

    seeds = list((await session.execute(seed_stmt)).scalars().all())
    pairs = await collect_transfer_suggestions(session, seeds, eager_options=_EAGER)
    return TransferSuggestionResponse(
        suggestions=[
            TransferSuggestionItem(left=left, right=right, delta_seconds=delta)
            for left, right, delta in pairs
        ],
        import_log_id=resolved_log_id,
    )


@router.get("/{transaction_id}/transfer-matches", response_model=TransferMatchResponse)
async def list_transfer_matches(
    transaction_id: int, session: AsyncSession = Depends(get_session)
) -> TransferMatchResponse:
    transaction = await _load_transaction(session, transaction_id)
    ranked = await find_transfer_match_candidates(session, transaction, eager_options=_EAGER)
    return TransferMatchResponse(
        candidates=[
            TransferMatchCandidate(transaction=candidate, delta_seconds=delta)
            for candidate, delta in ranked
        ]
    )


@router.post("/{transaction_id}/import-hashes", response_model=TransactionRead)
async def attach_transaction_import_hash(
    transaction_id: int,
    payload: ImportHashAttach,
    session: AsyncSession = Depends(get_session),
) -> Transaction:
    """Force-link a statement fingerprint to an existing transaction.

    Used when CSV soft-match misses (different description/time, or destination
    leg of a transfer). Idempotent when the digest is already on this row.
    """
    transaction = await _load_transaction(session, transaction_id)
    allowed_accounts = {transaction.account_id}
    if (
        transaction.type == TransactionType.TRANSFER
        and transaction.transfer_account_id is not None
    ):
        allowed_accounts.add(transaction.transfer_account_id)
    if payload.account_id not in allowed_accounts:
        raise HTTPException(
            status_code=400,
            detail="account_id must be the transaction account or its transfer counterpart",
        )

    # Conflict if this digest already belongs to a different transaction.
    owner = (
        await session.execute(
            select(TransactionImportHash).where(
                TransactionImportHash.account_id == payload.account_id,
                TransactionImportHash.import_hash == payload.import_hash,
            )
        )
    ).scalar_one_or_none()
    if owner is not None and owner.transaction_id != transaction_id:
        raise HTTPException(
            status_code=409,
            detail="Duplicate import_hash for this account",
        )

    # Ensure relationship is loaded for backfill_import_hash.
    _ = transaction.import_hashes
    backfill_import_hash(transaction, payload.account_id, payload.import_hash)
    await session.commit()
    return await _load_transaction(session, transaction_id)


@router.post("/merge-transfer", response_model=TransactionRead, status_code=201)
async def merge_transfer(
    payload: TransferMergeRequest, session: AsyncSession = Depends(get_session)
) -> Transaction:
    source = await session.get(Transaction, payload.source_transaction_id)
    destination = await session.get(Transaction, payload.destination_transaction_id)
    if source is None or destination is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    transfer = await merge_into_transfer(
        session,
        source=source,
        destination=destination,
        transfer_amount=payload.transfer_amount,
        exchange_rate=payload.exchange_rate,
        fee_amount=payload.fee_amount,
    )
    return await _load_transaction(session, transfer.id)


@router.post("", response_model=TransactionRead, status_code=201)
async def create_transaction(payload: TransactionCreate, session: AsyncSession = Depends(get_session)) -> Transaction:
    await _ensure_category_matches_type(session, payload.category_id, payload.type)
    refund_rows: list[RefundAllocation] = []
    if payload.type == TransactionType.REFUND:
        alloc_inputs = await _resolve_refund_allocation_inputs(
            session,
            refund_amount=payload.amount,
            allocations=payload.refund_allocations,
            refund_of_transaction_id=payload.refund_of_transaction_id,
        )
        refund_rows = await ensure_refund_allocations(
            session,
            refund_amount=payload.amount,
            allocations=alloc_inputs,
        )
    fields = payload.model_dump(exclude={"tag_ids", "splits", "refund_allocations"})
    digest = fields.pop("import_hash", None)
    if payload.type in (TransactionType.EXPENSE, TransactionType.REFUND):
        await ensure_cashback_category_for_account(
            session,
            cashback_category_id=payload.cashback_category_id,
            account_id=payload.account_id,
            tx_date=fields["date"],
        )
    if payload.type == TransactionType.EXPENSE:
        fields["cashback_amount"] = await resolve_expense_cashback_amount(
            session,
            account_id=payload.account_id,
            cashback_category_id=payload.cashback_category_id,
            amount=payload.amount,
            tx_date=fields["date"],
            explicit_amount=payload.cashback_amount,
            amount_provided=payload.cashback_amount is not None,
        )
    if refund_rows:
        # Keep legacy FK in sync with the first linked purchase.
        fields["refund_of_transaction_id"] = refund_rows[0].expense_transaction_id
    transaction = Transaction(**fields)
    attach_import_hash(transaction, payload.account_id, digest)
    transaction.tags = await _resolve_tags(session, payload.tag_ids)
    if payload.splits:
        transaction.splits = await _build_splits(session, payload.splits, payload.type)
    if refund_rows:
        transaction.refund_allocations = refund_rows
    session.add(transaction)
    try:
        await session.commit()
    except Exception as exc:
        await session.rollback()
        # Unique (account_id, import_hash) — treat as a client-visible conflict.
        detail = str(exc)
        if payload.import_hash and (
            "uq_transactions_account_import_hash" in detail
            or "uq_transaction_import_hashes_account_hash" in detail
        ):
            raise HTTPException(status_code=409, detail="Duplicate import_hash for this account") from exc
        raise
    return await _load_transaction(session, transaction.id)


@router.post("/import/gpb-html", response_model=GpbHtmlConvertResult)
async def convert_gpb_html_statement(payload: GpbHtmlConvertRequest) -> GpbHtmlConvertResult:
    """Turn a pasted Gazprombank history HTML fragment into a CSV the existing
    import wizard (tbank-compatible headers) can consume. No DB writes."""
    today = payload.today or date_.today()
    csv_text, row_count = convert_gpb_html_to_csv(payload.html, today=today)
    if row_count == 0:
        raise HTTPException(status_code=400, detail="No operations found in HTML")
    return GpbHtmlConvertResult(csv=csv_text, row_count=row_count)


@router.post("/import/alfa-html", response_model=AlfaHtmlConvertResult)
async def convert_alfa_html_statement(payload: AlfaHtmlConvertRequest) -> AlfaHtmlConvertResult:
    """Turn a pasted Alfa-Bank history HTML fragment into Alfa CSV the import
    wizard (alfabank preset) can consume. No DB writes."""
    today = payload.today or date_.today()
    csv_text, row_count = convert_alfa_html_to_csv(payload.html, today=today)
    if row_count == 0:
        raise HTTPException(status_code=400, detail="No operations found in HTML")
    return AlfaHtmlConvertResult(csv=csv_text, row_count=row_count)


@router.post("/bulk", response_model=TransactionBulkCreateResult, status_code=201)
async def bulk_create_transactions(
    payload: TransactionBulkCreate, session: AsyncSession = Depends(get_session)
) -> TransactionBulkCreateResult:
    """CSV import lands here — see schemas.TransactionBulkCreate. Bad rows
    still 400 the whole request; rows whose import_hash already exists on
    the account are skipped instead of aborting. Rows that match an older
    transaction by date/amount/description (any type) without that hash yet
    get the fingerprint backfilled instead of a duplicate insert."""
    # Pre-validate refund allocations (same rules as single create).
    bulk_refund_allocs: dict[int, list[RefundAllocationInput]] = {}
    for index, item in enumerate(payload.items):
        await _ensure_category_matches_type(session, item.category_id, item.type)
        if item.type == TransactionType.REFUND:
            bulk_refund_allocs[index] = await _resolve_refund_allocation_inputs(
                session,
                refund_amount=item.amount,
                allocations=item.refund_allocations,
                refund_of_transaction_id=item.refund_of_transaction_id,
            )
            await ensure_refund_allocations(
                session,
                refund_amount=item.amount,
                allocations=bulk_refund_allocs[index],
            )
        if item.type in (TransactionType.EXPENSE, TransactionType.REFUND):
            await ensure_cashback_category_for_account(
                session,
                cashback_category_id=item.cashback_category_id,
                account_id=item.account_id,
                tx_date=item.date,
            )

    hashes_by_account: dict[int, set[str]] = {}
    for item in payload.items:
        if item.import_hash:
            hashes_by_account.setdefault(item.account_id, set()).add(item.import_hash)

    # Dedupe against both legs stored after merge-transfer (and migrated legacy hashes).
    existing_hashes: set[tuple[int, str]] = set()
    for account_id, hashes in hashes_by_account.items():
        rows = await session.execute(
            select(TransactionImportHash.account_id, TransactionImportHash.import_hash).where(
                TransactionImportHash.account_id == account_id,
                TransactionImportHash.import_hash.in_(hashes),
            )
        )
        existing_hashes.update((row[0], row[1]) for row in rows.all())

    transactions = []
    skipped = 0
    hashes_backfilled = 0
    created_import_log_id: int | None = None
    seen_in_batch: set[tuple[int, str]] = set()
    for index, item in enumerate(payload.items):
        if item.import_hash:
            key = (item.account_id, item.import_hash)
            if key in existing_hashes or key in seen_in_batch:
                skipped += 1
                continue
            seen_in_batch.add(key)

            # Older rows (incl. expense→transfer) may lack this fingerprint —
            # attach it instead of inserting a second expense. Also match the
            # destination leg via transfer_account_id after merge-transfer.
            match = (
                await session.execute(
                    select(Transaction)
                    .options(selectinload(Transaction.import_hashes))
                    .where(
                        or_(
                            Transaction.account_id == item.account_id,
                            Transaction.transfer_account_id == item.account_id,
                        ),
                        Transaction.date == item.date,
                        Transaction.amount == item.amount,
                        func.lower(func.trim(Transaction.description)) == item.description.strip().lower(),
                    )
                    .order_by(Transaction.id.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if match is not None and backfill_import_hash(match, item.account_id, item.import_hash):
                hashes_backfilled += 1
                existing_hashes.add(key)
                continue
            if match is not None:
                # Same identity already has this digest via another path — treat as skip.
                skipped += 1
                continue

        fields = item.model_dump(exclude={"tag_ids", "splits", "refund_allocations"})
        digest = fields.pop("import_hash", None)
        if item.type == TransactionType.EXPENSE:
            fields["cashback_amount"] = await resolve_expense_cashback_amount(
                session,
                account_id=item.account_id,
                cashback_category_id=item.cashback_category_id,
                amount=item.amount,
                tx_date=fields["date"],
                explicit_amount=item.cashback_amount,
                amount_provided=item.cashback_amount is not None,
            )
        refund_rows: list[RefundAllocation] = []
        if item.type == TransactionType.REFUND:
            alloc_inputs = bulk_refund_allocs[index]
            refund_rows = await ensure_refund_allocations(
                session,
                refund_amount=item.amount,
                allocations=alloc_inputs,
            )
            fields["refund_of_transaction_id"] = refund_rows[0].expense_transaction_id
        transaction = Transaction(**fields)
        attach_import_hash(transaction, item.account_id, digest)
        transaction.tags = await _resolve_tags(session, item.tag_ids)
        if item.splits:
            transaction.splits = await _build_splits(session, item.splits, item.type)
        if refund_rows:
            transaction.refund_allocations = refund_rows
        transactions.append(transaction)

    if transactions or hashes_backfilled:
        if transactions:
            # One ImportLog per bulk call that actually inserts rows — skips /
            # hash backfills do not get a new import number.
            import_log = ImportLog(
                imported_at=datetime.now(timezone.utc),
                source=payload.source,
            )
            session.add(import_log)
            await session.flush()
            created_import_log_id = import_log.id
            for transaction in transactions:
                transaction.import_log_id = import_log.id
            session.add_all(transactions)
        await session.commit()
        log_destructive(
            "transactions.bulk_created",
            count=len(transactions),
            skipped_duplicates=skipped,
            hashes_backfilled=hashes_backfilled,
        )
    return TransactionBulkCreateResult(
        created=len(transactions),
        skipped_duplicates=skipped,
        hashes_backfilled=hashes_backfilled,
        import_log_id=created_import_log_id,
    )


@router.patch("/{transaction_id}", response_model=TransactionRead)
async def update_transaction(
    transaction_id: int, payload: TransactionUpdate, session: AsyncSession = Depends(get_session)
) -> Transaction:
    # Eager-loads tags and splits — assigning transaction.tags/splits below
    # would otherwise lazy-load the current collection first to diff
    # against, which async SQLAlchemy can't do outside an explicit await
    # (MissingGreenlet).
    transaction = await session.get(
        Transaction,
        transaction_id,
        options=[
            selectinload(Transaction.tags),
            selectinload(Transaction.splits),
            selectinload(Transaction.refund_allocations),
        ],
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    updates = payload.model_dump(
        exclude_unset=True, exclude={"tag_ids", "splits", "refund_allocations"}
    )
    # Checks run against the row as it would look after the patch, not just
    # the fields sent: switching type alone can invalidate fields left
    # untouched.
    effective_type = updates.get("type", transaction.type)
    effective_category_id = updates.get("category_id", transaction.category_id)
    effective_account_id = updates.get("account_id", transaction.account_id)
    effective_transfer_account_id = updates.get("transfer_account_id", transaction.transfer_account_id)
    effective_refund_of = updates.get("refund_of_transaction_id", transaction.refund_of_transaction_id)
    effective_amount = updates.get("amount", transaction.amount)
    effective_cashback_category_id = updates.get("cashback_category_id", transaction.cashback_category_id)
    effective_cashback_amount = updates.get("cashback_amount", transaction.cashback_amount)
    effective_is_cashback = updates.get("is_cashback", transaction.is_cashback)

    if "occurred_at" in updates or "date" in updates:
        date_value, occurred_at = normalize_occurred_at(
            date=updates.get("date", transaction.date if "occurred_at" not in updates else None),
            occurred_at=updates.get("occurred_at", transaction.occurred_at if "date" not in updates else None),
        )
        updates["date"] = date_value
        updates["occurred_at"] = occurred_at

    await _ensure_category_matches_type(session, effective_category_id, effective_type)
    if effective_type in (TransactionType.EXPENSE, TransactionType.REFUND):
        effective_tx_date = updates.get("date", transaction.date)
        await ensure_cashback_category_for_account(
            session,
            cashback_category_id=effective_cashback_category_id,
            account_id=effective_account_id,
            tx_date=effective_tx_date,
        )
    violation = transfer_rule_violation(
        type=effective_type,
        account_id=effective_account_id,
        transfer_account_id=effective_transfer_account_id,
        category_id=effective_category_id,
    )
    if violation:
        raise HTTPException(status_code=400, detail=violation)
    existing_alloc_count = len(transaction.refund_allocations)
    patch_alloc_count = (
        len(payload.refund_allocations)
        if payload.refund_allocations is not None
        else existing_alloc_count
    )
    refund_violation = refund_rule_violation(
        type=effective_type,
        refund_of_transaction_id=effective_refund_of,
        category_id=effective_category_id,
        transfer_account_id=effective_transfer_account_id,
        require_link=True,
        allocation_count=patch_alloc_count if effective_type == TransactionType.REFUND else 0,
    )
    if refund_violation:
        raise HTTPException(status_code=400, detail=refund_violation)

    if effective_type == TransactionType.TRANSFER:
        # Becoming a transfer always clears cashback (merge path does the same).
        updates["cashback_category_id"] = None
        updates["cashback_amount"] = None
        updates["is_cashback"] = False
        effective_cashback_category_id = None
        effective_cashback_amount = None
        effective_is_cashback = False
        if updates.get("transfer_amount", transaction.transfer_amount) is None and "transfer_amount" not in updates:
            updates["transfer_amount"] = effective_amount
    elif (
        "type" in updates
        and effective_type == TransactionType.REFUND
        and transaction.type != TransactionType.REFUND
    ):
        # Becoming a refund (from income, expense, …) must not keep purchase
        # cashback or is_cashback. UI clears fields on type change; partial
        # PATCH may omit them; a full form save used to re-send a positive
        # amount — drop that carry-over. Explicit clawback (negative) is kept.
        updates["is_cashback"] = False
        effective_is_cashback = False
        amount_in_patch = "cashback_amount" in updates
        explicit_amount = updates.get("cashback_amount") if amount_in_patch else None
        keep_clawback = (
            amount_in_patch
            and explicit_amount is not None
            and explicit_amount < 0
        )
        if not keep_clawback:
            updates["cashback_amount"] = None
            updates["cashback_category_id"] = None
            effective_cashback_amount = None
            effective_cashback_category_id = None
    elif effective_type == TransactionType.EXPENSE:
        amount_provided = "cashback_amount" in updates
        should_recompute = not amount_provided and (
            "cashback_category_id" in updates
            or "amount" in updates
            or "account_id" in updates
            or "date" in updates
            or "occurred_at" in updates
        )
        if amount_provided or should_recompute or (
            effective_cashback_category_id is not None and transaction.cashback_amount is None
        ):
            tx_date = updates.get("date", transaction.date)
            resolved = await resolve_expense_cashback_amount(
                session,
                account_id=effective_account_id,
                cashback_category_id=effective_cashback_category_id,
                amount=effective_amount,
                tx_date=tx_date,
                explicit_amount=updates.get("cashback_amount") if amount_provided else None,
                amount_provided=amount_provided,
            )
            updates["cashback_amount"] = resolved
            effective_cashback_amount = resolved

    cashback_violation = cashback_rule_violation(
        type=effective_type,
        cashback_category_id=effective_cashback_category_id,
        cashback_amount=effective_cashback_amount,
        is_cashback=bool(effective_is_cashback),
    )
    if cashback_violation:
        raise HTTPException(status_code=400, detail=cashback_violation)

    new_refund_rows: list[RefundAllocation] | None = None
    if effective_type == TransactionType.REFUND:
        if payload.refund_allocations is not None or "refund_of_transaction_id" in updates or "amount" in updates:
            alloc_inputs = await _resolve_refund_allocation_inputs(
                session,
                refund_amount=effective_amount,
                allocations=payload.refund_allocations
                if payload.refund_allocations is not None
                else [
                    RefundAllocationInput(
                        expense_transaction_id=row.expense_transaction_id,
                        amount=row.amount,
                    )
                    for row in transaction.refund_allocations
                ]
                or None,
                refund_of_transaction_id=effective_refund_of,
                exclude_refund_id=transaction_id,
            )
            new_refund_rows = await ensure_refund_allocations(
                session,
                refund_amount=effective_amount,
                allocations=alloc_inputs,
                exclude_refund_id=transaction_id,
            )
            updates["refund_of_transaction_id"] = new_refund_rows[0].expense_transaction_id

    if payload.splits is not None:
        split_count = len(payload.splits)
        split_total = sum((s.amount for s in payload.splits), Decimal("0")) if payload.splits else None
    else:
        # Splits weren't touched by this patch — check the existing rows as
        # they stand. Reading straight off the ORM objects here (not
        # rebuilding TransactionSplitInput) on purpose: an existing split's
        # category_id can be None if that category was since deleted, and
        # the sum check below needs none of that — only tags/category
        # values that were actually just fetched from the caller could ever
        # need to be re-validated, and those go through payload.splits above.
        split_count = len(transaction.splits)
        split_total = sum((s.amount for s in transaction.splits), Decimal("0")) if transaction.splits else None
    split_violation = split_rule_violation(
        type=effective_type,
        amount=effective_amount,
        category_id=effective_category_id,
        split_count=split_count,
        split_total=split_total,
    )
    if split_violation:
        raise HTTPException(status_code=400, detail=split_violation)

    for field, value in updates.items():
        setattr(transaction, field, value)
    if payload.tag_ids is not None:
        transaction.tags = await _resolve_tags(session, payload.tag_ids)
    if payload.splits is not None:
        transaction.splits = await _build_splits(session, payload.splits, effective_type)
    if effective_type != TransactionType.REFUND:
        transaction.refund_allocations = []
        if "refund_of_transaction_id" not in updates:
            transaction.refund_of_transaction_id = None
    elif new_refund_rows is not None:
        transaction.refund_allocations = new_refund_rows
    await session.commit()
    return await _load_transaction(session, transaction_id)


@router.delete("/{transaction_id}", status_code=204)
async def delete_transaction(transaction_id: int, session: AsyncSession = Depends(get_session)) -> None:
    transaction = await session.get(Transaction, transaction_id)
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    # Merged transfers restore archived expense/income legs; others hard-delete.
    await delete_transaction_with_merge_restore(session, transaction)
