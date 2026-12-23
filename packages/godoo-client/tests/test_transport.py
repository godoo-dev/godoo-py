"""Tests for JsonRpcTransport using respx mock."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from godoo.client.errors import (
    OdooAccessError,
    OdooAuthError,
    OdooMissingError,
    OdooNetworkError,
    OdooRpcError,
    OdooTimeoutError,
    OdooValidationError,
)
from godoo.client.rpc import JsonRpcTransport, OdooSessionInfo

BASE_URL = "http://odoo.test"
DB = "testdb"


def _jsonrpc_result(result):
    return {"jsonrpc": "2.0", "id": 1, "result": result}


def _jsonrpc_error(exception_type=None, name=None, message="Error", code=-32000):
    data = {}
    if exception_type:
        data["exception_type"] = exception_type
    if name:
        data["name"] = name
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {
            "code": code,
            "message": message,
            "data": data,
        },
    }


@pytest.fixture
def transport():
    t = JsonRpcTransport(BASE_URL, DB)
    yield t


@pytest.mark.parametrize("source", ["message", "arguments", "fallback"])
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Cannot read /srv/odoo/demo.py.", "Cannot read <server-path>."),
        ('File "/srv/a.py", line 2', 'File "<server-path>", line 2'),
        (r'File "C:\Program Files\demo.py"', 'File "<server-path>"'),
        (r"Check C:\Program Files\demo.py now", "Check <server-path> now"),
        ("See file:///srv/odoo/demo.py", "See <server-path>"),
        ('Expected "/" got "x"', 'Expected "/" got "x"'),
        (r"Check C:\odoo\demo.py or D:/data/x", "Check <server-path> or <server-path>"),
        (r"Missing \\server\share\demo.py", "Missing <server-path>"),
        ("Read/write A/B or 1 / 2", "Read/write A/B or 1 / 2"),
        ("See https://example.org/a/b?next=/help", "See https://example.org/a/b?next=/help"),
        ("/srv/demo.py https://example.org/a/b", "<server-path> https://example.org/a/b"),
    ],
)
def test_rpc_display_sources(transport, source, text, expected):
    data = {"exception_type": "validation_error", "debug": "private traceback"}
    if source != "fallback":
        data[source] = text
    error = transport._categorize_error({"message": text if source == "fallback" else "Error", "data": data})
    assert isinstance(error, OdooValidationError)
    assert error.raw is data
    assert str(error) == error.to_json()["message"] == expected
    assert error.human_message == error.to_json()["human_message"] == (None if source == "fallback" else expected)
    assert "private traceback" not in str(error.to_json())


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [("hello", "hello"), (["first /srv/a.py", "second"], "first <server-path>"), ([], None), (None, None)],
)
@pytest.mark.parametrize("message", [None, "", "  "])
def test_rpc_empty_messages(transport, arguments, expected, message):
    data = {"message": " ", "arguments": arguments, "debug": "private traceback"}
    error = transport._categorize_error({"message": message, "data": data})
    assert str(error) == error.to_json()["message"] == (expected or "Unknown RPC error")
    assert error.human_message == error.to_json()["human_message"] == expected


@respx.mock
@pytest.mark.asyncio
async def test_authenticate_success(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(200, json=_jsonrpc_result(2)))
    session = await transport.authenticate("admin", "admin")
    assert isinstance(session, OdooSessionInfo)
    assert session.uid == 2
    assert session.db == DB
    assert transport.is_authenticated() if hasattr(transport, "is_authenticated") else transport.session is not None


@respx.mock
@pytest.mark.asyncio
async def test_authenticate_false_uid_raises(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(200, json=_jsonrpc_result(False)))
    with pytest.raises(OdooAuthError):
        await transport.authenticate("admin", "wrong")


@respx.mock
@pytest.mark.asyncio
async def test_authenticate_zero_uid_raises(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(200, json=_jsonrpc_result(0)))
    with pytest.raises(OdooAuthError):
        await transport.authenticate("admin", "wrong")


@respx.mock
@pytest.mark.asyncio
async def test_call_after_auth(transport):
    # First authenticate
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        side_effect=[
            httpx.Response(200, json=_jsonrpc_result(2)),
            httpx.Response(200, json=_jsonrpc_result([{"id": 1, "name": "Test"}])),
        ]
    )
    await transport.authenticate("admin", "admin")
    result = await transport.call("res.partner", "search_read", [[]], {})
    assert result == [{"id": 1, "name": "Test"}]


@respx.mock
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"jsonrpc": "2.0", "id": 1}, None),
        (_jsonrpc_result(None), None),
        (_jsonrpc_result(False), False),
    ],
)
async def test_empty_results(transport, body, expected):
    route = respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(200, json=body))
    assert await transport.call_rpc("object.execute_kw", {}) is expected
    assert route.call_count == 1


@respx.mock
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({}, KeyError),
        ({"jsonrpc": "2.0"}, KeyError),
        ({"jsonrpc": "2.0", "id": 99}, KeyError),
        ({"jsonrpc": "1.0", "id": 1}, KeyError),
        ([], TypeError),
        (None, TypeError),
    ],
)
async def test_malformed_envelope_without_result_raises(transport, body, error):
    # json=None would send an empty body instead of a JSON null.
    respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(200, text=json.dumps(body)))
    with pytest.raises(error):
        await transport.call_rpc("object.execute_kw", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_validation_by_exception_type(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(exception_type="validation_error"))
    )
    with pytest.raises(OdooValidationError):
        await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_user_error_by_exception_type(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(exception_type="user_error"))
    )
    with pytest.raises(OdooValidationError):
        await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_access_error_by_name(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(name="odoo.exceptions.AccessError"))
    )
    with pytest.raises(OdooAccessError):
        await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_missing_error(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(exception_type="missing_error"))
    )
    with pytest.raises(OdooMissingError):
        await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_access_denied_by_exception_type(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(exception_type="access_denied"))
    )
    with pytest.raises(OdooAuthError):
        await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_AccessDenied_by_name(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(name="odoo.exceptions.AccessDenied"))
    )
    with pytest.raises(OdooAuthError):
        await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_http_500_raises_network_error(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(500, text="Internal Server Error"))
    with pytest.raises(OdooNetworkError):
        await transport.call_rpc("common.authenticate", {})


@pytest.mark.asyncio
async def test_connection_error_raises_network_error(transport):
    with respx.mock:
        respx.post(f"{BASE_URL}/jsonrpc").mock(side_effect=httpx.ConnectError("Connection refused"))
        with pytest.raises(OdooNetworkError):
            await transport.call_rpc("common.authenticate", {})


@respx.mock
@pytest.mark.asyncio
async def test_error_categorization_generic_rpc_error(transport):
    respx.post(f"{BASE_URL}/jsonrpc").mock(
        return_value=httpx.Response(200, json=_jsonrpc_error(name="some.other.Error"))
    )
    with pytest.raises(OdooRpcError):
        await transport.call_rpc("common.authenticate", {})


@pytest.mark.asyncio
async def test_session_is_none_initially(transport):
    assert transport.session is None


@pytest.mark.asyncio
async def test_logout_clears_session(transport):
    with respx.mock:
        respx.post(f"{BASE_URL}/jsonrpc").mock(return_value=httpx.Response(200, json=_jsonrpc_result(2)))
        await transport.authenticate("admin", "admin")
        assert transport.session is not None
        transport.logout()
        assert transport.session is None


@pytest.mark.asyncio
async def test_read_timeout_raises_odoo_timeout_error(transport):
    with respx.mock:
        respx.post(f"{BASE_URL}/jsonrpc").mock(side_effect=httpx.ReadTimeout("timed out"))
        with pytest.raises(OdooTimeoutError):
            await transport.call_rpc("common.authenticate", {})


@pytest.mark.asyncio
async def test_connect_timeout_raises_odoo_timeout_error(transport):
    with respx.mock:
        respx.post(f"{BASE_URL}/jsonrpc").mock(side_effect=httpx.ConnectTimeout("timed out"))
        with pytest.raises(OdooTimeoutError):
            await transport.call_rpc("common.authenticate", {})


def test_transport_timeout_param_accepted():
    t = JsonRpcTransport(BASE_URL, DB, timeout=30.0)
    assert t._client.timeout.read == 30.0


def test_transport_disables_keepalive_pooling():
    t = JsonRpcTransport(BASE_URL, DB)
    assert t._limits.max_keepalive_connections == 0
