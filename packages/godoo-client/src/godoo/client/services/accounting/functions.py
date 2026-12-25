"""Accounting service — standalone async functions."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from godoo.client.services.accounting.types import (
    CashAccount,
    DaysToPayResult,
    ReconciliationLine,
    ReconciliationTrace,
    ResolvedPartner,
)

if TYPE_CHECKING:
    from godoo.client.client import OdooClient


# ---------------------------------------------------------------------------
# Many2one helpers
# ---------------------------------------------------------------------------


def _m2o_id(value: Any) -> int | None:
    """Extract the integer ID from a many2one field value.

    Read the ID from the first item of the pair. An unset relation arrives
    as ``False``. See atlas:base/field-types-many2one-asymmetry.
    """
    if isinstance(value, list) and len(value) >= 1:
        return int(value[0])
    if isinstance(value, int) and value:
        return value
    return None


def _m2o_name(value: Any) -> str:
    """Extract the display name from a many2one field value."""
    if isinstance(value, list) and len(value) >= 2:
        return str(value[1])
    return ""


# ---------------------------------------------------------------------------
# Cash / bank accounts
# ---------------------------------------------------------------------------


async def discover_cash_accounts(client: OdooClient) -> list[CashAccount]:
    """Find cash and bank journals. See atlas:modules/accounting-cash-account-discovery-via-journals."""
    journals = await client.search_read(
        "account.journal",
        [("type", "in", ["cash", "bank"])],
        fields=["id", "name", "code", "company_id"],
    )
    return [
        CashAccount(
            id=j["id"],
            name=j["name"],
            code=j["code"],
            company_id=_m2o_id(j["company_id"]) or 0,
        )
        for j in journals
    ]


async def get_cash_account_ids(client: OdooClient) -> list[int]:
    """Return IDs of all cash/bank journals."""
    accounts = await discover_cash_accounts(client)
    return [a.id for a in accounts]


# ---------------------------------------------------------------------------
# Reconciliation tracing
# ---------------------------------------------------------------------------


async def trace_reconciliation(
    client: OdooClient,
    move_line_id: int,
) -> ReconciliationTrace:
    """Trace the full reconciliation for a given move line."""
    lines = await client.read(
        "account.move.line",
        move_line_id,
        fields=["id", "full_reconcile_id"],
    )
    if not lines:
        return ReconciliationTrace(full_reconcile_id=None)
    full_rec = lines[0].get("full_reconcile_id")
    full_rec_id = _m2o_id(full_rec)
    if full_rec_id is None:
        return ReconciliationTrace(full_reconcile_id=None)
    # atlas: modules/accounting-days-to-pay-via-full-reconcile
    # Fetch all lines with the same full_reconcile_id
    rec_lines = await client.search_read(
        "account.move.line",
        [("full_reconcile_id", "=", full_rec_id)],
        fields=["id", "move_id", "account_id", "debit", "credit", "date", "name"],
    )
    parsed = [
        ReconciliationLine(
            id=r["id"],
            move_id=_m2o_id(r["move_id"]) or 0,
            account_id=_m2o_id(r["account_id"]) or 0,
            debit=float(r.get("debit", 0)),
            credit=float(r.get("credit", 0)),
            date=r.get("date", ""),
            name=r.get("name", ""),
        )
        for r in rec_lines
    ]
    return ReconciliationTrace(full_reconcile_id=full_rec_id, lines=parsed)


# ---------------------------------------------------------------------------
# Partner resolution
# ---------------------------------------------------------------------------


async def resolve_partner_from_move(
    client: OdooClient,
    move_id: int,
) -> ResolvedPartner | None:
    """Resolve the partner from an account.move."""
    moves = await client.read(
        "account.move",
        move_id,
        fields=["partner_id"],
    )
    if not moves:
        return None
    partner_id = _m2o_id(moves[0].get("partner_id"))
    if partner_id is None:
        return None
    partners = await client.read(
        "res.partner",
        partner_id,
        fields=["id", "name", "vat"],
    )
    if not partners:
        return None
    p = partners[0]
    return ResolvedPartner(
        id=p["id"],
        name=p.get("name", ""),
        vat=p.get("vat") or None,
    )


# ---------------------------------------------------------------------------
# Closing-entry detection
# ---------------------------------------------------------------------------


def is_closing_entry_from_lines(lines: list[dict[str, Any]]) -> bool:
    """Detect if a set of move lines looks like a year-end closing entry.

    Heuristic: all lines reference accounts starting with '1' (assets/liabilities)
    and they net to zero.
    """
    if not lines:
        return False
    total = sum(float(ln.get("debit", 0)) - float(ln.get("credit", 0)) for ln in lines)
    if abs(total) > 0.01:
        return False
    # Check if journal is of type 'situation' or name hints
    for line in lines:
        name = line.get("name", "").lower()
        if "closing" in name or "clôture" in name:
            return True
    return False


async def is_closing_entry(
    client: OdooClient,
    move_id: int,
) -> bool:
    """Check whether an account.move is a closing entry."""
    lines = await client.search_read(
        "account.move.line",
        [("move_id", "=", move_id)],
        fields=["id", "debit", "credit", "name", "account_id"],
    )
    return is_closing_entry_from_lines(lines)


# ---------------------------------------------------------------------------
# Days to pay
# ---------------------------------------------------------------------------


async def _settlement_date(client: OdooClient, move_id: int) -> str | None:
    """Return the date an invoice was settled, or ``None`` while it is open."""
    # atlas: modules/accounting-days-to-pay-via-full-reconcile
    lines = await client.search_read(
        "account.move.line",
        [
            ("move_id", "=", move_id),
            ("account_id.account_type", "in", ["asset_receivable", "liability_payable"]),
        ],
        fields=["reconciled"],
    )
    if not lines or not all(line["reconciled"] for line in lines):
        return None
    line_ids = [line["id"] for line in lines]
    partials = await client.search_read(
        "account.partial.reconcile",
        ["|", ("debit_move_id", "in", line_ids), ("credit_move_id", "in", line_ids)],
        fields=["debit_move_id", "credit_move_id", "exchange_move_id"],
    )
    matched = {_m2o_id(p[side]) for p in partials for side in ("debit_move_id", "credit_move_id")}
    # Odoo matches the exchange difference of a payment with the invoice line too,
    # in an entry that can be dated later, such as at the end of the month.
    exchange_moves = [p["exchange_move_id"][0] for p in partials if p["exchange_move_id"]]
    counterparts = await client.search_read(
        "account.move.line",
        [("id", "in", list(matched - set(line_ids))), ("move_id", "not in", exchange_moves)],
        fields=["date"],
        order="date desc",
        limit=1,
    )
    return counterparts[0]["date"] if counterparts else None


async def calculate_days_to_pay(
    client: OdooClient,
    move_id: int,
) -> DaysToPayResult:
    """Calculate days from invoice date to the date the invoice was settled.

    An invoice is settled once every one of its receivable or payable lines is
    reconciled, whatever its ``payment_state``. ``payment_date`` is then the
    latest date among the entries matched with those lines: payments, but also
    credit notes and write-offs. The exchange-difference entry that Odoo books
    with a payment in a foreign currency is ignored. One that Odoo 17 or 18 books
    only on completing the full reconciliation is not recognized and can set the
    date. Until the invoice is settled, or when no entry is matched,
    ``payment_date`` and ``days_to_pay`` are ``None``.

    ``days_to_pay`` is 0 when the settlement predates the invoice.

    See atlas:modules/accounting-days-to-pay-via-full-reconcile.
    """
    moves = await client.read("account.move", move_id, fields=["invoice_date"])
    inv_date_str = (moves[0].get("invoice_date") or "") if moves else ""
    pay_date_str = await _settlement_date(client, move_id) if inv_date_str else None
    if pay_date_str is None:
        return DaysToPayResult(move_id=move_id, invoice_date=inv_date_str, payment_date=None, days_to_pay=None)
    inv_date = datetime.strptime(inv_date_str, "%Y-%m-%d")
    pay_date = datetime.strptime(pay_date_str, "%Y-%m-%d")
    return DaysToPayResult(
        move_id=move_id,
        invoice_date=inv_date_str,
        payment_date=pay_date_str,
        days_to_pay=max((pay_date - inv_date).days, 0),
    )


# ---------------------------------------------------------------------------
# Cash balance & posted move lines
# ---------------------------------------------------------------------------


async def get_cash_balance(
    client: OdooClient,
    journal_id: int,
) -> float:
    """Get the current balance for a cash/bank journal."""
    lines = await client.search_read(
        "account.move.line",
        [
            ("journal_id", "=", journal_id),
            # atlas: modules/accounting-filter-posted-state
            ("parent_state", "=", "posted"),
        ],
        fields=["debit", "credit"],
    )
    return sum(float(ln.get("debit", 0)) - float(ln.get("credit", 0)) for ln in lines)


async def get_posted_move_lines(
    client: OdooClient,
    domain: list[Any] | None = None,
    *,
    limit: int | None = None,
    order: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch posted journal items with an extra filter."""
    # atlas: modules/accounting-filter-posted-state
    base_domain: list[Any] = [("parent_state", "=", "posted")]
    if domain:
        base_domain.extend(domain)
    kwargs: dict[str, Any] = {
        "fields": ["id", "move_id", "account_id", "debit", "credit", "date", "name", "partner_id"],
    }
    if limit is not None:
        kwargs["limit"] = limit
    if order is not None:
        kwargs["order"] = order
    return await client.search_read("account.move.line", base_domain, **kwargs)
