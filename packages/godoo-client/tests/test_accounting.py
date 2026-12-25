"""Tests for the accounting service."""

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
import respx
from godoo.client import OdooClient, OdooClientConfig
from godoo.client.services.accounting import (
    AccountingService,
    _m2o_id,
    _m2o_name,
    calculate_days_to_pay,
    is_closing_entry_from_lines,
)

BASE_URL = "http://odoo.test"
DB = "testdb"


def _rpc_response(result, id=1) -> httpx.Response:
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": id, "result": result})


def _make_client() -> OdooClient:
    return OdooClient(OdooClientConfig(url=BASE_URL, database=DB, username="admin", password="admin"))


@pytest.fixture
async def auth_client():
    client = _make_client()
    with respx.mock:
        respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=_rpc_response(2))
        await client.authenticate()
    yield client
    await client.aclose()


# ---------------------------------------------------------------------------
# m2o helpers
# ---------------------------------------------------------------------------


def test_m2o_id_list():
    assert _m2o_id([42, "Partner"]) == 42


def test_m2o_id_int():
    assert _m2o_id(7) == 7


def test_m2o_id_false():
    assert _m2o_id(False) is None


def test_m2o_id_empty_list():
    assert _m2o_id([]) is None


def test_m2o_name_list():
    assert _m2o_name([42, "Partner"]) == "Partner"


def test_m2o_name_false():
    assert _m2o_name(False) == ""


def test_m2o_name_int():
    assert _m2o_name(7) == ""


# ---------------------------------------------------------------------------
# is_closing_entry_from_lines
# ---------------------------------------------------------------------------


def test_is_closing_entry_empty():
    assert is_closing_entry_from_lines([]) is False


def test_is_closing_entry_nets_nonzero():
    lines = [{"debit": 100, "credit": 0, "name": "closing"}]
    assert is_closing_entry_from_lines(lines) is False


def test_is_closing_entry_closing_name():
    lines = [
        {"debit": 100, "credit": 0, "name": "Year-end closing"},
        {"debit": 0, "credit": 100, "name": "Year-end closing"},
    ]
    assert is_closing_entry_from_lines(lines) is True


def test_is_closing_entry_no_hint():
    lines = [
        {"debit": 100, "credit": 0, "name": "Regular entry"},
        {"debit": 0, "credit": 100, "name": "Regular entry"},
    ]
    assert is_closing_entry_from_lines(lines) is False


# ---------------------------------------------------------------------------
# discover_cash_accounts — mock
# ---------------------------------------------------------------------------


@respx.mock
@pytest.mark.asyncio
async def test_discover_cash_accounts(auth_client):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=_rpc_response(
            [
                {"id": 1, "name": "Cash", "code": "CSH", "company_id": [1, "My Company"]},
                {"id": 2, "name": "Bank", "code": "BNK", "company_id": [1, "My Company"]},
            ]
        )
    )
    svc = AccountingService(auth_client)
    accounts = await svc.discover_cash_accounts()
    assert len(accounts) == 2
    assert accounts[0].name == "Cash"
    assert accounts[0].company_id == 1


# ---------------------------------------------------------------------------
# calculate_days_to_pay
# ---------------------------------------------------------------------------

INVOICE = 1


def _line(id: int, move: int, date: str, *, reconciled: bool = True) -> dict[str, Any]:
    account_type = "asset_receivable" if move == INVOICE else "other"
    return {
        "id": id,
        "move_id": move,
        "date": date,
        "reconciled": reconciled,
        "account_id.account_type": account_type,
    }


def _partial(debit: int, credit: int, exchange_move: int | None = None) -> dict[str, Any]:
    return {
        "debit_move_id": [debit, "debit"],
        "credit_move_id": [credit, "credit"],
        "exchange_move_id": [exchange_move, "EXCH"] if exchange_move else False,
    }


class _Ledger:
    """Answers the reads of calculate_days_to_pay from in-memory records."""

    def __init__(self, lines: list[dict[str, Any]], partials: list[dict[str, Any]]) -> None:
        self._records = {"account.move.line": lines, "account.partial.reconcile": partials}

    async def read(self, model: str, ids: int, fields: list[str]) -> list[dict[str, Any]]:
        return [{"id": ids, "invoice_date": "2026-01-01"}]

    async def search_read(
        self, model: str, domain: list[Any], *, fields: list[str], order: str = "", limit: int | None = None
    ) -> list[dict[str, Any]]:
        def matches(record: dict[str, Any], leaf: tuple[str, str, Any]) -> bool:
            name, operator, expected = leaf
            value = record[name][0] if isinstance(record[name], list) else record[name]
            if operator == "=":
                return bool(value == expected)
            return (value in expected) == (operator == "in")

        combine = any if domain[0] == "|" else all
        leaves = [leaf for leaf in domain if leaf != "|"]
        found = [r for r in self._records[model] if combine(matches(r, leaf) for leaf in leaves)]
        if order == "date desc":
            found.sort(key=lambda r: r["date"], reverse=True)
        return found[:limit]


@pytest.mark.parametrize(
    ("lines", "partials", "payment_date", "days"),
    [
        pytest.param(
            # Line 20 is another invoice settled by the same payment.
            [_line(10, INVOICE, "2026-01-01"), _line(20, 2, "2026-02-10"), _line(30, 3, "2026-01-20")],
            [_partial(10, 30), _partial(20, 30)],
            "2026-01-20",
            19,
            id="other invoice in the group is later",
        ),
        pytest.param(
            [_line(10, INVOICE, "2026-01-01"), _line(30, 3, "2026-01-10"), _line(40, 4, "2026-01-20")],
            [_partial(10, 30), _partial(10, 40)],
            "2026-01-20",
            19,
            id="latest of two payments",
        ),
        pytest.param(
            [_line(10, INVOICE, "2026-01-01"), _line(30, 3, "2026-01-20")],
            [_partial(30, 10)],
            "2026-01-20",
            19,
            id="vendor bill",
        ),
        pytest.param(
            [_line(10, INVOICE, "2026-01-01"), _line(30, 3, "2026-01-20"), _line(50, 5, "2026-01-31")],
            [_partial(10, 30, exchange_move=5), _partial(10, 50)],
            "2026-01-20",
            19,
            id="exchange difference is later",
        ),
        pytest.param(
            [
                _line(10, INVOICE, "2026-01-01"),
                _line(11, INVOICE, "2026-01-01"),
                _line(30, 3, "2026-01-10"),
                _line(40, 4, "2026-02-03"),
            ],
            [_partial(10, 30), _partial(11, 40)],
            "2026-02-03",
            33,
            id="two instalments",
        ),
        pytest.param(
            [
                _line(10, INVOICE, "2026-01-01"),
                _line(11, INVOICE, "2026-01-01", reconciled=False),
                _line(30, 3, "2026-01-10"),
            ],
            [_partial(10, 30)],
            None,
            None,
            id="open instalment",
        ),
        pytest.param([_line(10, INVOICE, "2026-01-01")], [], None, None, id="nothing matched"),
        pytest.param(
            [_line(10, INVOICE, "2026-01-01"), _line(30, 3, "2025-12-20")],
            [_partial(10, 30)],
            "2025-12-20",
            0,
            id="paid in advance",
        ),
    ],
)
async def test_calculate_days_to_pay(
    lines: list[dict[str, Any]], partials: list[dict[str, Any]], payment_date: str | None, days: int | None
) -> None:
    result = await calculate_days_to_pay(cast("OdooClient", _Ledger(lines, partials)), INVOICE)
    assert (result.payment_date, result.days_to_pay) == (payment_date, days)
