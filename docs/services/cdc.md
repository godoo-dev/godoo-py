# CDC Service (Change Data Capture)

Access via `client.cdc`.  Reads Odoo's native field-change audit log stored in
`mail.tracking.value`.

## Requirements

- The model must inherit `mail.thread`
- Fields you want to track must have `tracking=True` in their definition
- To read changes with `get_history` or `get_feed`, the connected user must be in
  the Settings group (`base.group_system`). Odoo gives other users an access error
  on `mail.tracking.value`
  <!-- atlas: mail/tracking-value-columns -->

## Methods

### check

Diagnostic method -- verify whether a model supports change tracking:

```python
result = await client.cdc.check("sale.order")
print(result.has_tracking)     # True
print(result.tracked_fields)   # ["state", "partner_id", "amount_total", ...]
```

Returns a `CdcCheckResult` with `model`, `has_tracking`, and `tracked_fields`.

<!-- atlas: mail/tracking-field-introspection -->
`has_tracking` is true only when the model inherits `mail.thread` and has tracked
fields. `tracked_fields` lists the tracked fields either way. For example,
`account.move.line` has tracked fields but does not inherit `mail.thread`, so
`has_tracking` is `False` and `tracked_fields` is not empty.

`check` does not test whether the connected user can read the changes.

### get_history

Fetch all tracked changes for a single record:

```python
from godoo.client.services.cdc.types import GetHistoryOptions

events = await client.cdc.get_history(
    "sale.order",
    42,
    GetHistoryOptions(field_names=["state"], limit=10),
)
for event in events:
    print(f"{event.date}: {event.field_description} "
          f"changed from {event.old_value.display!r} "
          f"to {event.new_value.display!r}")
```

### get_feed

Async iterator over **all** changes for a model, paginated automatically:

```python
from godoo.client.services.cdc.types import GetFeedOptions

feed = client.cdc.get_feed(
    GetFeedOptions(model="sale.order", batch_size=200)
)
async for event in feed:
    print(event.id, event.field_name, event.new_value.display)
```

## Cursor-based pagination

The feed uses **id-based cursors** (not timestamps).  This avoids sub-second
precision issues with `create_date` that could cause events to be skipped or
duplicated.

Set `since_id` to resume from a previous position:

```python
feed = client.cdc.get_feed(
    GetFeedOptions(model="sale.order", since_id=last_seen_id)
)
```

## Field cache

Field metadata (`ir.model.fields`) is cached across pages within a single feed
iteration to minimise RPC calls. If a field was deleted, its events keep the name
and label that Odoo saved when it was deleted.

## Types

### TrackingEvent

| Field | Type | Description |
|---|---|---|
| `id` | `int` | mail.tracking.value ID |
| `field_name` | `str` | Technical field name |
| `field_description` | `str` | Human-readable field label |
| `old_value` | `TypedValue` | Previous value |
| `new_value` | `TypedValue` | New value |
| `date` | `str` | ISO datetime of the change |
| `author` | `str` | User who made the change |
| `message_id` | `int \| None` | Related mail.message ID |

### TypedValue

| Field | Type | Description |
|---|---|---|
| `raw` | `Any` | Raw value from Odoo |
| `display` | `str` | Human-readable display string |

What `raw` holds depends on the field type:

<!-- atlas: mail/tracking-value-columns -->
- **Selection:** the label, such as `"Opportunity"`, not the key `"opportunity"`.
  Odoo's tracking does not store the key, so do not compare `raw` with selection keys
- **Many2one:** the record ID; `display` is the record's name at the time of the change
- **Text:** the full text
- **Many2many:** the display names, without IDs

### GetFeedOptions

| Field | Type | Default | Description |
|---|---|---|---|
| `model` | `str` | required | Model technical name |
| `res_ids` | `list[int] \| None` | `None` | Filter to specific record IDs |
| `field_names` | `list[str] \| None` | `None` | Filter to specific fields |
| `batch_size` | `int` | `100` | Records per RPC page |
| `since_id` | `int` | `0` | Resume cursor |
