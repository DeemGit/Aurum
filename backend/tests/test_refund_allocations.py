"""Multi-expense refund allocations and surplus-as-income."""
from httpx import AsyncClient

from tests.helpers import money, txn_payload


async def test_multi_expense_refund_with_surplus(client: AsyncClient, categories):
    account = (await client.get("/accounts")).json()[0]
    cat = categories.get("Groceries") or next(iter(categories.values()))

    e1 = await client.post(
        "/transactions",
        json=txn_payload(account["id"], amount="100.00", category_id=cat["id"], date="2026-10-01", description="A"),
    )
    e2 = await client.post(
        "/transactions",
        json=txn_payload(account["id"], amount="80.00", category_id=cat["id"], date="2026-10-02", description="B"),
    )
    assert e1.status_code == 201 and e2.status_code == 201
    expense1 = e1.json()
    expense2 = e2.json()

    refund = await client.post(
        "/transactions",
        json={
            **txn_payload(account["id"], type="refund", amount="200.00", date="2026-11-01", description="Return"),
            "category_id": None,
            "refund_allocations": [
                {"expense_transaction_id": expense1["id"], "amount": "100.00"},
                {"expense_transaction_id": expense2["id"], "amount": "50.00"},
            ],
        },
    )
    assert refund.status_code == 201, refund.text
    body = refund.json()
    assert len(body["refund_allocations"]) == 2
    assert money(body["refund_unallocated"]) == money("50.00")
    assert body["refund_of"]["id"] == expense1["id"]

    # Allocation over remaining must fail.
    bad = await client.post(
        "/transactions",
        json={
            **txn_payload(account["id"], type="refund", amount="10.00", date="2026-11-02", description="Bad"),
            "category_id": None,
            "refund_allocations": [
                {"expense_transaction_id": expense1["id"], "amount": "1.00"},
            ],
        },
    )
    assert bad.status_code == 400, bad.text


async def test_allocation_total_over_refund_rejected(client: AsyncClient, categories):
    account = (await client.get("/accounts")).json()[0]
    cat = categories.get("Groceries") or next(iter(categories.values()))
    expense = (
        await client.post(
            "/transactions",
            json=txn_payload(account["id"], amount="100.00", category_id=cat["id"], date="2026-09-01"),
        )
    ).json()

    response = await client.post(
        "/transactions",
        json={
            **txn_payload(account["id"], type="refund", amount="50.00", date="2026-09-10", description="Over"),
            "category_id": None,
            "refund_allocations": [
                {"expense_transaction_id": expense["id"], "amount": "60.00"},
            ],
        },
    )
    assert response.status_code == 422
