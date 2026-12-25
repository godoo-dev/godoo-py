"""CDC (Change Data Capture) service — standalone async functions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from godoo.client.services.cdc.resolver import resolve_values
from godoo.client.services.cdc.types import (
    CdcCheckResult,
    GetFeedOptions,
    GetHistoryOptions,
    TrackingEvent,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from godoo.client.client import OdooClient

_TRACKING_FIELDS = [
    "id",
    "field_id",
    "field_info",
    "old_value_integer",
    "new_value_integer",
    "old_value_float",
    "new_value_float",
    "old_value_char",
    "new_value_char",
    "old_value_datetime",
    "new_value_datetime",
    "old_value_text",
    "new_value_text",
    "mail_message_id",
    "create_date",
]


class _TrackedField(NamedTuple):
    name: str
    description: str
    field_type: str


_UNKNOWN_FIELD = _TrackedField("", "", "char")


def _many2one_id(value: Any) -> int | None:
    raw = value[0] if isinstance(value, list) and value else value
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _field_names_domain(field_names: list[str]) -> list[Any]:
    # A deleted field has no field_id, so its name can only be matched after reading field_info.
    return ["|", ("field_id.name", "in", field_names), ("field_id", "=", False)]


async def _load_fields(client: OdooClient, rows: list[dict[str, Any]], known: dict[int, _TrackedField]) -> None:
    """Add the fields that ``rows`` refer to and ``known`` lacks."""
    ids = {fid for row in rows if (fid := _many2one_id(row.get("field_id"))) is not None}
    missing = sorted(ids - known.keys())
    if not missing:
        return
    records = await client.search_read(
        "ir.model.fields",
        [("id", "in", missing)],
        fields=["name", "field_description", "ttype"],
    )
    for rec in records:
        known[rec["id"]] = _TrackedField(rec["name"], rec["field_description"], rec["ttype"])


def _row_field(row: dict[str, Any], known: dict[int, _TrackedField]) -> _TrackedField:
    field_id = _many2one_id(row.get("field_id"))
    if field_id is not None:
        return known.get(field_id, _UNKNOWN_FIELD)
    # atlas: mail/tracking-value-columns
    # Odoo keeps the description of a deleted field in field_info.
    info = row.get("field_info") or {}
    return _TrackedField(info.get("name", ""), info.get("desc", ""), info.get("type", "char"))


def _build_event(row: dict[str, Any], tracked: _TrackedField, msg: dict[str, Any]) -> TrackingEvent:
    old_val, new_val = resolve_values(row, tracked.field_type)
    author = msg.get("author_id")
    return TrackingEvent(
        id=row["id"],
        field_name=tracked.name,
        field_description=tracked.description,
        old_value=old_val,
        new_value=new_val,
        date=msg.get("date", ""),
        author=author[1] if isinstance(author, list) and len(author) >= 2 else "",
        message_id=_many2one_id(row.get("mail_message_id")),
    )


async def check(
    client: OdooClient,
    model: str,
) -> CdcCheckResult:
    """Check whether changes to a model's own records are tracked.

    ``has_tracking`` is true only for a model that inherits ``mail.thread`` and
    has tracked fields. ``tracked_fields`` lists the tracked fields either way:
    ``account.move.line`` has some, but no messages of its own.
    """
    # atlas: mail/tracking-field-introspection
    # On Odoo 18, is_mail_thread identifies mail.thread models; inherited_model_ids
    # does not list mixins.
    # atlas: base/model-inheritance-metadata
    threads = await client.search_read(
        "ir.model",
        [("model", "=", model), ("is_mail_thread", "=", True)],
        fields=["id"],
        limit=1,
    )
    fields = await client.search_read(
        "ir.model.fields",
        [("model", "=", model), ("tracking", "!=", False)],
        fields=["name"],
    )
    tracked = [f["name"] for f in fields]
    return CdcCheckResult(
        model=model,
        has_tracking=bool(threads and tracked),
        tracked_fields=tracked,
    )


async def get_history(
    client: OdooClient,
    model: str,
    res_id: int,
    options: GetHistoryOptions | None = None,
) -> list[TrackingEvent]:
    """Fetch tracking history for a specific record.

    Odoo lets only the Settings group (``base.group_system``) read tracking values.
    """
    opts = options or GetHistoryOptions()
    # First get message IDs for this record
    msg_domain: list[Any] = [
        ("model", "=", model),
        ("res_id", "=", res_id),
    ]
    if opts.since:
        msg_domain.append(("date", ">=", opts.since))
    messages = await client.search_read(
        "mail.message",
        msg_domain,
        fields=["id", "date", "author_id"],
        order="date desc",
        **({"limit": opts.limit} if opts.limit else {}),
    )
    if not messages:
        return []
    msg_ids = [m["id"] for m in messages]
    msg_map = {m["id"]: m for m in messages}

    # Fetch tracking values
    tv_domain: list[Any] = [("mail_message_id", "in", msg_ids)]
    if opts.field_names:
        tv_domain.extend(_field_names_domain(opts.field_names))
    tracking_rows = await client.search_read(
        "mail.tracking.value",
        tv_domain,
        fields=_TRACKING_FIELDS,
        order="id desc",
    )
    known: dict[int, _TrackedField] = {}
    await _load_fields(client, tracking_rows, known)

    events: list[TrackingEvent] = []
    for row in tracking_rows:
        tracked = _row_field(row, known)
        if opts.field_names and tracked.name not in opts.field_names:
            continue
        msg_id = _many2one_id(row.get("mail_message_id"))
        events.append(_build_event(row, tracked, msg_map.get(msg_id, {}) if msg_id is not None else {}))
    return events


async def _messages_for_records(client: OdooClient, model: str, res_ids: list[int]) -> list[dict[str, Any]]:
    msg_domain: list[Any] = [
        ("model", "=", model),
        ("res_id", "in", res_ids),
    ]
    return await client.search_read("mail.message", msg_domain, fields=["id", "date", "author_id"])


async def _messages_for_rows(client: OdooClient, tracking_rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    all_msg_ids = list(
        {
            r["mail_message_id"][0] if isinstance(r.get("mail_message_id"), list) else r.get("mail_message_id")
            for r in tracking_rows
            if r.get("mail_message_id")
        }
    )
    if not all_msg_ids:
        return {}
    msgs = await client.read(
        "mail.message",
        [mid for mid in all_msg_ids if isinstance(mid, int)],
        fields=["id", "date", "author_id"],
    )
    return {m["id"]: m for m in msgs}


async def get_feed(
    client: OdooClient,
    options: GetFeedOptions,
) -> AsyncIterator[TrackingEvent]:
    """Async generator yielding tracking events using id-based cursor pagination.

    Odoo lets only the Settings group (``base.group_system``) read tracking values.
    """
    cursor = options.since_id
    known: dict[int, _TrackedField] = {}

    while True:
        # Build domain for mail.tracking.value
        domain: list[Any] = [("id", ">", cursor)]

        # If we have specific res_ids, find messages first
        msg_map: dict[int, dict[str, Any]] = {}
        if options.res_ids is not None:
            messages = await _messages_for_records(client, options.model, options.res_ids)
            if not messages:
                return
            domain.append(("mail_message_id", "in", [m["id"] for m in messages]))
            msg_map = {m["id"]: m for m in messages}
        else:
            # Reading messages of other models can fail: Odoo checks access to their records.
            domain.append(("mail_message_id.model", "=", options.model))

        if options.field_names:
            domain.extend(_field_names_domain(options.field_names))

        tracking_rows = await client.search_read(
            "mail.tracking.value",
            domain,
            fields=_TRACKING_FIELDS,
            order="id asc",
            limit=options.batch_size,
        )
        if not tracking_rows:
            return

        # If we don't have a msg_map yet, build one
        if not msg_map:
            msg_map = await _messages_for_rows(client, tracking_rows)

        await _load_fields(client, tracking_rows, known)

        for row in tracking_rows:
            cursor = row["id"]
            msg_id = _many2one_id(row.get("mail_message_id"))
            msg = msg_map.get(msg_id, {}) if msg_id is not None else {}
            tracked = _row_field(row, known)
            if options.field_names and tracked.name not in options.field_names:
                continue
            yield _build_event(row, tracked, msg)

        if len(tracking_rows) < options.batch_size:
            return
