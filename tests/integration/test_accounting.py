from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

if TYPE_CHECKING:
    from godoo.client import OdooClient


async def _partner(client: OdooClient) -> int:
    partner: int = await client.create("res.partner", {"name": f"Days to pay {uuid4()}"})
    return partner


async def _invoice(client: OdooClient, partner: int, date: str, amount: float, **values: Any) -> int:
    line = {"name": "Service", "quantity": 1, "price_unit": amount, "tax_ids": [[6, 0, []]]}
    move: int = await client.create(
        "account.move",
        {
            "move_type": "out_invoice",
            "partner_id": partner,
            "invoice_date": date,
            "invoice_date_due": date,
            "invoice_line_ids": [[0, 0, line]],
            **values,
        },
    )
    await client.call("account.move", "action_post", [[move]], {})
    return move


async def _pay(client: OdooClient, invoices: list[int], date: str, **values: Any) -> None:
    context = {"context": {"active_model": "account.move", "active_ids": invoices}}
    wizard = await client.call(
        "account.payment.register", "create", [{"payment_date": date, "group_payment": True, **values}], context
    )
    await client.call("account.payment.register", "action_create_payments", [[wizard]], context)


async def _days_to_pay(client: OdooClient, move: int) -> tuple[str | None, int | None]:
    result = await client.accounting.calculate_days_to_pay(move)
    return result.payment_date, result.days_to_pay


@pytest.mark.integration
class TestDaysToPayIntegration:
    async def test_payment_shared_with_a_later_invoice(self, client: OdooClient) -> None:
        partner = await _partner(client)
        early = await _invoice(client, partner, "2026-01-01", 100)
        late = await _invoice(client, partner, "2026-02-10", 50)
        await _pay(client, [early, late], "2026-01-20")

        assert await _days_to_pay(client, early) == ("2026-01-20", 19)

    async def test_paid_without_full_reconcile(self, client: OdooClient) -> None:
        partner = await _partner(client)
        # Odoo allocates a payment by due date, so the first invoice is paid in full.
        paid = await _invoice(client, partner, "2026-01-01", 100)
        partial = await _invoice(client, partner, "2026-01-02", 50)
        await _pay(client, [paid, partial], "2026-01-20", amount=120)

        assert await _days_to_pay(client, paid) == ("2026-01-20", 19)
        assert await _days_to_pay(client, partial) == (None, None)

    async def test_vendor_bill(self, client: OdooClient) -> None:
        bill = await _invoice(client, await _partner(client), "2026-01-01", 100, move_type="in_invoice")
        await _pay(client, [bill], "2026-01-20")

        assert await _days_to_pay(client, bill) == ("2026-01-20", 19)

    async def test_exchange_difference_entry_is_ignored(self, client: OdooClient) -> None:
        # No ISO currency code starts with a digit.
        currency = await client.create("res.currency", {"name": f"9{uuid4().hex[:2].upper()}", "symbol": "¤"})
        for date, rate in (("2026-01-01", 1.0), ("2026-01-15", 2.0)):
            await client.create("res.currency.rate", {"currency_id": currency, "name": date, "rate": rate})
        invoice = await _invoice(client, await _partner(client), "2026-01-01", 100, currency_id=currency)
        await _pay(client, [invoice], "2026-01-20", currency_id=currency)

        assert await _days_to_pay(client, invoice) == ("2026-01-20", 19)
