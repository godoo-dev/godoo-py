from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from godoo.client.errors import OdooRpcError

if TYPE_CHECKING:
    from godoo.client import OdooClient


@pytest.mark.integration
class TestCRUDIntegration:
    async def test_generic_call_read(self, client: OdooClient, odoo) -> None:
        assert client.is_authenticated()
        session = client.get_session()
        assert session is not None
        assert session.uid > 0
        assert session.db == odoo.database
        partner_id = await client.create("res.partner", {"name": "Godoo Python call partner"})
        try:
            rows = await client.call("res.partner", "read", [[partner_id], ["display_name"]], {})
            assert isinstance(rows, list)
            assert len(rows) == 1
            assert rows[0]["id"] == partner_id
            assert isinstance(rows[0]["display_name"], str)
            assert rows[0]["display_name"]
        finally:
            await client.unlink("res.partner", partner_id)

    async def test_method_returning_none(self, client: OdooClient) -> None:
        model = "res.partner.category"
        tag_id = await client.create(model, {"name": "Godoo Python archive tag"})
        try:
            assert await client.call(model, "action_archive", [[tag_id]], {}) is None
            rows = await client.read(model, tag_id, ["active"])
            assert rows[0]["active"] is False
        finally:
            await client.unlink(model, tag_id)

    async def test_search_partners(self, client: OdooClient) -> None:
        ids = await client.search("res.partner", limit=5)
        assert isinstance(ids, list)
        assert len(ids) <= 5

    async def test_create_read_write_unlink(self, client: OdooClient) -> None:
        # Create
        partner_id = await client.create("res.partner", {"name": "Test CRUD Partner"})
        assert isinstance(partner_id, int)

        # Read
        records = await client.read("res.partner", partner_id, ["name"])
        assert records[0]["name"] == "Test CRUD Partner"

        # Write
        await client.write("res.partner", partner_id, {"name": "Updated Partner"})
        records = await client.read("res.partner", partner_id, ["name"])
        assert records[0]["name"] == "Updated Partner"

        # Unlink
        result = await client.unlink("res.partner", partner_id)
        assert result is True

    async def test_search_read(self, client: OdooClient) -> None:
        records = await client.search_read(
            "res.partner",
            [["is_company", "=", True]],
            fields=["name", "email"],
            limit=3,
        )
        assert isinstance(records, list)
        for rec in records:
            assert "name" in rec

    async def test_search_count(self, client: OdooClient) -> None:
        count = await client.search_count("res.partner")
        assert isinstance(count, int)
        assert count > 0

    async def test_partner_document_rollback(self, client: OdooClient) -> None:
        model = "res.partner"
        spec = {"name": {}, "category_id": {"fields": {"name": {}}}}
        tag = await client.create("res.partner.category", {"name": "Document tag"})
        partner = None
        try:
            values = {"name": "Document", "category_id": {"$commands": [{"op": "link", "id": tag}]}}
            rows = await client.document_save(model, values, spec, validate=True)
            partner = rows[0]["id"]
            assert rows[0]["category_id"][0]["name"] == "Document tag"
            page = await client.document_search_read(model, [["id", "=", partner]], spec, limit=1)
            assert page["records"] == rows
            bad = {"name": "Changed", "category_id": {"$commands": [{"op": "link", "id": 2147483647}]}}
            with pytest.raises(OdooRpcError):
                await client.document_save(model, bad, spec, record_id=partner)
            assert await client.document_read(model, partner, spec) == rows
        finally:
            if partner is not None:
                await client.unlink(model, partner)
            await client.unlink("res.partner.category", tag)
