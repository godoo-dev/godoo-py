"""Tests for the CDC service."""

from __future__ import annotations

import inspect
import json
from typing import Any

import httpx
import pytest
import respx
from godoo.client import OdooClient, OdooClientConfig
from godoo.client.services.cdc import CdcService, clear_cache, get_cached, set_cached
from godoo.client.services.cdc.resolver import resolve_values
from godoo.client.services.cdc.types import FieldMeta, GetFeedOptions, GetHistoryOptions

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
    clear_cache()
    yield client
    await client.aclose()
    clear_cache()


# ---------------------------------------------------------------------------
# resolver — different field types
# ---------------------------------------------------------------------------


def test_resolve_integer():
    row = {"old_value_integer": 5, "new_value_integer": 10}
    old, new = resolve_values(row, "integer")
    assert old.raw == 5
    assert new.raw == 10
    assert old.display == "5"


def test_resolve_float():
    row = {"old_value_float": 1.5, "new_value_float": 3.0}
    old, new = resolve_values(row, "float")
    assert old.raw == 1.5
    assert new.raw == 3.0


def test_resolve_char():
    row = {"old_value_char": "draft", "new_value_char": "posted"}
    old, new = resolve_values(row, "char")
    assert old.raw == "draft"
    assert new.raw == "posted"


@pytest.mark.parametrize("field_type", ["text", "html"])
def test_resolve_text_reads_text_columns(field_type):
    row = {"old_value_char": False, "new_value_char": False, "old_value_text": "Old", "new_value_text": "New"}
    old, new = resolve_values(row, field_type)
    assert (old.raw, old.display, new.raw, new.display) == ("Old", "Old", "New", "New")


def test_resolve_text_falls_back_to_char_and_keeps_empty():
    row = {"old_value_char": "Old", "new_value_char": False, "old_value_text": False, "new_value_text": False}
    old, new = resolve_values(row, "text")
    assert old.raw == "Old"
    assert (new.raw, new.display) == (False, "")


def test_resolve_selection_is_the_label():
    row = {"old_value_char": "Quotation", "new_value_char": "Sales Order", "old_value_text": False}
    old, new = resolve_values(row, "selection")
    assert (old.raw, old.display) == ("Quotation", "Quotation")
    assert (new.raw, new.display) == ("Sales Order", "Sales Order")


def test_resolve_many2one():
    row = {
        "old_value_integer": 1,
        "old_value_char": "Partner A",
        "new_value_integer": 2,
        "new_value_char": "Partner B",
    }
    old, new = resolve_values(row, "many2one")
    assert old.raw == 1
    assert old.display == "Partner A"
    assert new.raw == 2
    assert new.display == "Partner B"


def test_resolve_boolean():
    row = {"old_value_integer": 0, "new_value_integer": 1}
    old, new = resolve_values(row, "boolean")
    assert old.raw is False
    assert new.raw is True


def test_resolve_datetime():
    row = {"old_value_datetime": "2026-01-01 00:00:00", "new_value_datetime": "2026-01-02 00:00:00"}
    old, _new = resolve_values(row, "datetime")
    assert old.raw == "2026-01-01 00:00:00"


# ---------------------------------------------------------------------------
# field_cache
# ---------------------------------------------------------------------------


def test_cache_set_and_get():
    clear_cache()
    meta = FieldMeta(name="state", field_type="selection")
    set_cached("sale.order", "state", meta)
    result = get_cached("sale.order", "state")
    assert result is not None
    assert result.field_type == "selection"


def test_cache_miss():
    clear_cache()
    assert get_cached("sale.order", "nonexistent") is None


# ---------------------------------------------------------------------------
# check — mock
# ---------------------------------------------------------------------------


class _FakeOdoo:
    """Answers search_read/read per model with canned rows and records the calls."""

    def __init__(self, answers: dict[str, list[Any]]) -> None:
        self._answers = answers
        self.calls: list[tuple[str, list[Any], dict[str, Any]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        _db, _uid, _password, model, _method, args, kwargs = json.loads(request.content)["params"]["args"]
        self.calls.append((model, args, kwargs))
        pages = self._answers[model]
        return _rpc_response(pages.pop(0) if len(pages) > 1 else pages[0])

    def domains(self, model: str) -> list[Any]:
        return [args[0] for called, args, _ in self.calls if called == model]


def _mock(answers: dict[str, list[Any]]) -> _FakeOdoo:
    fake = _FakeOdoo(answers)
    respx.post(f"{BASE_URL}/jsonrpc").mock(side_effect=fake)
    return fake


@respx.mock
@pytest.mark.parametrize(
    ("threads", "fields", "has_tracking"),
    [
        ([{"id": 7}], ["state", "partner_id"], True),
        ([], ["account_id"], False),  # account.move.line: tracked fields, no mail.thread
        ([{"id": 7}], [], False),
    ],
)
async def test_check_needs_mail_thread_and_tracked_fields(auth_client, threads, fields, has_tracking):
    _mock({"ir.model": [threads], "ir.model.fields": [[{"id": i, "name": n} for i, n in enumerate(fields)]]})
    result = await CdcService(auth_client).check("some.model")
    assert result.has_tracking is has_tracking
    assert result.tracked_fields == fields


# ---------------------------------------------------------------------------
# get_history / get_feed — Odoo 18 rows
# ---------------------------------------------------------------------------

_FIELDS = [
    {"id": 11, "name": "type", "field_description": "Type", "ttype": "selection"},
    {"id": 12, "name": "x_note", "field_description": "Note", "ttype": "text"},
]


def _row(row_id: int, message_id: int, field_id: Any, **values: Any) -> dict[str, Any]:
    empty = {f"{side}_value_{kind}": False for side in ("old", "new") for kind in ("char", "text", "datetime")}
    return {
        "id": row_id,
        "mail_message_id": [message_id, "message"],
        "field_id": field_id,
        "field_info": False,
        **empty,
        **values,
    }


def _message(message_id: int) -> dict[str, Any]:
    return {"id": message_id, "date": "2026-01-01 00:00:00", "author_id": [3, "Admin"]}


_TYPE_ROW = _row(1, 100, [11, "Type (crm.lead)"], old_value_char="Opportunity", new_value_char="Lead")
_TEXT_ROW = _row(2, 100, [12, "Note (crm.lead)"], old_value_text="Old", new_value_text="New")
_DELETED_ROW = _row(
    3,
    100,
    False,
    field_info={"name": "x_gone", "desc": "Gone", "type": "text", "sequence": 1},
    old_value_text="Before",
    new_value_text="After",
)


@respx.mock
async def test_get_history_resolves_field_id(auth_client):
    fake = _mock(
        {
            "mail.message": [[_message(100)]],
            "mail.tracking.value": [[_DELETED_ROW, _TEXT_ROW, _TYPE_ROW]],
            "ir.model.fields": [_FIELDS],
        }
    )
    events = await CdcService(auth_client).get_history("crm.lead", 5)
    assert [(e.field_name, e.field_description, e.old_value.raw, e.new_value.raw) for e in events] == [
        ("x_gone", "Gone", "Before", "After"),
        ("x_note", "Note", "Old", "New"),
        ("type", "Type", "Opportunity", "Lead"),
    ]
    assert {(e.date, e.author, e.message_id) for e in events} == {("2026-01-01 00:00:00", "Admin", 100)}
    requested = next(kwargs["fields"] for model, _, kwargs in fake.calls if model == "mail.tracking.value")
    assert {"field_id", "field_info"} <= set(requested)
    assert not {"field", "field_desc"} & set(requested)


@respx.mock
async def test_get_history_filters_by_field_name(auth_client):
    # Odoo returns every deleted-field row; the client keeps only the requested names.
    fake = _mock(
        {
            "mail.message": [[_message(100)]],
            "mail.tracking.value": [[_DELETED_ROW, _TYPE_ROW]],
            "ir.model.fields": [_FIELDS],
        }
    )
    events = await CdcService(auth_client).get_history("crm.lead", 5, GetHistoryOptions(field_names=["type"]))
    assert [e.field_name for e in events] == ["type"]
    assert fake.domains("mail.tracking.value") == [
        [["mail_message_id", "in", [100]], "|", ["field_id.name", "in", ["type"]], ["field_id", "=", False]]
    ]


@respx.mock
async def test_get_feed_pages_filters_and_caches_fields(auth_client):
    fake = _mock(
        {
            "mail.tracking.value": [[_TYPE_ROW, _DELETED_ROW], [{**_DELETED_ROW, "id": 4}, {**_TYPE_ROW, "id": 5}], []],
            "mail.message": [[_message(100)]],
            "ir.model.fields": [_FIELDS],
        }
    )
    options = GetFeedOptions(model="crm.lead", field_names=["type"], batch_size=2)
    events = [event async for event in CdcService(auth_client).get_feed(options)]
    assert [(e.id, e.field_name, e.new_value.raw) for e in events] == [(1, "type", "Lead"), (5, "type", "Lead")]
    # The cursor passes rows that were filtered out.
    assert [domain[0] for domain in fake.domains("mail.tracking.value")] == [
        ["id", ">", 0],
        ["id", ">", 3],
        ["id", ">", 5],
    ]
    assert all(["mail_message_id.model", "=", "crm.lead"] in domain for domain in fake.domains("mail.tracking.value"))
    assert len(fake.domains("ir.model.fields")) == 1


# ---------------------------------------------------------------------------
# get_feed — class API returns async iterator directly (FIXES-01)
# ---------------------------------------------------------------------------


def test_get_feed_is_not_coroutine_function():
    """CdcService.get_feed must be a plain def, not async def.

    If it were async def, calling client.cdc.get_feed(opts) would return
    a coroutine that must be awaited, not an async iterator that can be used
    directly in `async for`. The fix is to remove the `async` keyword from
    the method definition in service.py.
    """
    assert not inspect.iscoroutinefunction(CdcService.get_feed), (
        "CdcService.get_feed is declared `async def` but must be a plain `def` "
        "so it returns the async generator from functions.get_feed directly. "
        "Remove the `async` keyword from the method signature in service.py."
    )
