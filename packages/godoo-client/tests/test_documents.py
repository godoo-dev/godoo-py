from unittest.mock import AsyncMock, call

import pytest
from godoo.client import OdooClient, OdooClientConfig, SafetyContext
from godoo.client.errors import OdooSafetyError, OdooValidationError


@pytest.fixture
def transport():
    return AsyncMock()


@pytest.fixture
def client(transport):
    return OdooClient(OdooClientConfig("http://test", "db", "user", "pwd", transport_factory=lambda _: transport))


async def test_document_rpc_and_guard(client, transport):
    confirm = AsyncMock(return_value=False)
    client.set_safety_context(SafetyContext(confirm))
    spec = {"child_ids": {"fields": {"name": {}}}}
    rows = [{"id": 7, "child_ids": [{"name": "Child"}]}]
    page = {"length": 1, "records": rows}
    transport.call.side_effect = [rows, page]
    with client.with_context(lang="fr_FR"):
        assert await client.document_read("partner", [7], spec) == rows
    assert await client.document_search_read("partner", [], spec, limit=1) == page
    confirm.assert_not_awaited()
    with pytest.raises(OdooSafetyError):
        await client.document_save("partner", {"child_ids": {"$commands": [{"op": "delete", "id": 8}]}}, spec)
    assert confirm.await_args.args[0].level == "WRITE"
    assert transport.call.await_args_list == [
        call("partner", "web_read", [[7]], {"specification": spec, "context": {"lang": "fr_FR"}}),
        call("partner", "web_search_read", [], {"specification": spec, "domain": [], "limit": 1}),
    ]


async def test_one_save_for_nested_commands(client, transport):
    commands = [
        {"op": "create", "values": {"tags": {"$commands": [{"op": "set", "ids": [8, 9]}]}}},
        {"op": "update", "id": 2, "values": {"qty": 3}},
        {"op": "delete", "id": 4},
        {"op": "unlink", "id": 5},
        {"op": "link", "id": 6},
        {"op": "clear"},
    ]
    values = {"name": "Order", "lines": {"$commands": commands}, "data": {"other": True}}
    spec = {"name": {}}
    transport.call.return_value = [{"name": "Order"}]
    assert await client.document_save("order", values, spec, record_id=1) == [{"name": "Order"}]
    lines = [[0, 0, {"tags": [[6, 0, [8, 9]]]}], [1, 2, {"qty": 3}], [2, 4, 0], [3, 5, 0], [4, 6, 0], [5, 0, 0]]
    transport.call.assert_awaited_once_with(
        "order", "web_save", [[1], {**values, "lines": lines}], {"specification": spec}
    )


@pytest.mark.parametrize(
    "value",
    [
        {"$commands": [], "extra": 1},
        {"$commands": {}},
        {"$commands": [{"op": "other"}]},
        {"$commands": [{"op": "create", "values": []}]},
        {"$commands": [{"op": "clear", "id": 3}]},
        {"$commands": [{"op": "link", "id": True}]},
        {"$commands": [{"op": "set", "ids": [0]}]},
    ],
)
async def test_invalid_commands_never_save(client, transport, value):
    with pytest.raises(OdooValidationError):
        await client.document_save("order", {"lines": value}, {})
    transport.call.assert_not_awaited()


async def test_validated_create_reuses_metadata(client, transport):
    transport.call.side_effect = [
        {"lines": {"type": "one2many", "relation": "line"}},
        {"qty": {"type": "integer"}},
        [{"id": 1}],
    ]
    create = {"op": "create", "values": {"qty": 2}}
    assert await client.document_save("order", {"lines": {"$commands": [create, create]}}, {}, validate=True) == [
        {"id": 1}
    ]
    line = [0, 0, {"qty": 2}]
    assert [args.args[:2] for args in transport.call.await_args_list] == [
        ("order", "fields_get"),
        ("line", "fields_get"),
        ("order", "web_save"),
    ]
    assert transport.call.await_args.args[2] == [[], {"lines": [line, line]}]


@pytest.mark.parametrize("nested", [{"unknown": 1}, {"total": 1}, {"qty": {"$commands": []}}])
async def test_nested_validation(client, transport, nested):
    transport.call.side_effect = [
        {"lines": {"type": "one2many", "relation": "line"}},
        {"total": {"readonly": True}, "qty": {"type": "integer"}},
    ]
    values = {"lines": {"$commands": [{"op": "update", "id": 3, "values": nested}]}}
    with pytest.raises(OdooValidationError):
        await client.document_save("order", values, {}, validate=True)
    assert transport.call.await_count == 2


async def test_schema_bounds_cycles_and_detail(client, transport):
    fields = {"parent": {"type": "many2one", "relation": "partner"}}
    transport.call.return_value = fields
    assert await client.document_schema("partner") == {"model": "partner", "fields": fields}
    basic = ["type", "relation", "required", "readonly", "selection"]
    transport.call.assert_awaited_once_with("partner", "fields_get", [], {"attributes": basic})
    transport.call.reset_mock()
    schema = await client.document_schema("partner", depth=2, detail="full")
    assert schema["fields"]["parent"]["fields"]["parent"]["fields"] == fields
    transport.call.assert_awaited_once_with("partner", "fields_get", [], {"attributes": [*basic, "string", "help"]})
    with pytest.raises(OdooValidationError):
        await client.document_schema("partner", depth=3)
    with pytest.raises(OdooValidationError):
        await client.document_schema("partner", detail="other")
