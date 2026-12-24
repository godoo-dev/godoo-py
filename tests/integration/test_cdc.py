from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import pytest_asyncio
from godoo.client.services.cdc import GetFeedOptions, GetHistoryOptions

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from godoo.client import OdooClient
    from godoo.client.services.cdc import TrackingEvent

NOTE = "x_godoo_cdc_note"


@pytest_asyncio.fixture
async def note_field(client: OdooClient) -> AsyncIterator[int]:
    """A tracked text field on crm.lead, which has none of its own."""
    model = await client.search_read("ir.model", [("model", "=", "crm.lead")], fields=["id"])
    field_id = await client.create(
        "ir.model.fields",
        {
            "model_id": model[0]["id"],
            "name": NOTE,
            "ttype": "text",
            "field_description": "Godoo CDC note",
            "tracking": 1,
        },
    )
    try:
        yield field_id
    finally:
        if await client.search("ir.model.fields", [("id", "=", field_id)]):
            await client.unlink("ir.model.fields", field_id)


@pytest_asyncio.fixture
async def lead(client: OdooClient, note_field: int) -> AsyncIterator[int]:
    """A lead whose type and note were changed in two separate writes."""
    lead_id = await client.create("crm.lead", {"name": f"CDC {uuid4()}", "type": "opportunity", NOTE: "Old note"})
    try:
        await client.write("crm.lead", lead_id, {"type": "lead"})
        await client.write("crm.lead", lead_id, {NOTE: "New note"})
        yield lead_id
    finally:
        await client.unlink("crm.lead", lead_id)


def _changes(events: list[TrackingEvent]) -> dict[str, tuple[Any, Any]]:
    return {event.field_name: (event.old_value.raw, event.new_value.raw) for event in events}


EXPECTED = {"type": ("Opportunity", "Lead"), NOTE: ("Old note", "New note")}


@pytest.mark.integration
class TestCdcIntegration:
    async def test_get_history(self, client: OdooClient, lead: int) -> None:
        events = await client.cdc.get_history("crm.lead", lead)
        assert _changes(events) == EXPECTED
        note = next(event for event in events if event.field_name == NOTE)
        assert note.field_description == "Godoo CDC note"
        assert (note.old_value.display, note.new_value.display) == ("Old note", "New note")
        assert note.date and note.author and note.message_id

        only_type = await client.cdc.get_history("crm.lead", lead, GetHistoryOptions(field_names=["type"]))
        assert _changes(only_type) == {"type": EXPECTED["type"]}

    async def test_get_history_of_deleted_field(self, client: OdooClient, lead: int, note_field: int) -> None:
        await client.unlink("ir.model.fields", note_field)
        events = await client.cdc.get_history("crm.lead", lead, GetHistoryOptions(field_names=[NOTE]))
        assert _changes(events) == {NOTE: EXPECTED[NOTE]}

    async def test_get_feed(self, client: OdooClient, lead: int) -> None:
        async def feed(**options: Any) -> list[TrackingEvent]:
            return [event async for event in client.cdc.get_feed(GetFeedOptions(model="crm.lead", **options))]

        events = await feed(res_ids=[lead], batch_size=1)
        assert _changes(events) == EXPECTED
        assert [event.id for event in events] == sorted(event.id for event in events)

        resumed = await feed(res_ids=[lead], since_id=events[0].id)
        assert [event.id for event in resumed] == [event.id for event in events[1:]]

        # Without res_ids the feed covers the whole model.
        whole_model = await feed(field_names=[NOTE], since_id=events[0].id - 1)
        assert _changes(whole_model) == {NOTE: EXPECTED[NOTE]}

    async def test_check(self, client: OdooClient) -> None:
        lead = await client.cdc.check("crm.lead")
        assert lead.has_tracking is True
        assert "type" in lead.tracked_fields

        # Journal items have tracked fields but do not inherit mail.thread.
        journal_item = await client.cdc.check("account.move.line")
        assert journal_item.has_tracking is False
        assert "account_id" in journal_item.tracked_fields
