# Mail Service

Access via `client.mail`.  Provides methods for posting messages on Odoo records
that inherit `mail.thread`.

## Requirements

The target model **must** inherit `mail.thread`.  Most standard Odoo business
models (sale.order, account.move, helpdesk.ticket, etc.) already do.

## Methods

### post_internal_note

<!-- atlas: mail/chatter-note-vs-message -->
<!-- atlas: mail/chatter-follower-notifications -->

Post a note with `mail.mt_note` and `is_internal=True`. On Odoo 18, this
keeps the note out of the portal view. Internal followers subscribed to
notes may still receive a notification.

```python
msg_id = await client.mail.post_internal_note(
    "sale.order",
    42,
    "Customer confirmed delivery address by phone.",
)
```

### post_open_message

<!-- atlas: mail/chatter-note-vs-message -->
<!-- atlas: mail/chatter-follower-notifications -->

Post a comment with `mail.mt_comment`. Portal users may see it if they have
access to the record and message. Follower notifications depend on subscriptions.

```python
from godoo.client.services.mail.types import PostMessageOptions

msg_id = await client.mail.post_open_message(
    "sale.order",
    42,
    "Your order has been shipped!",
    options=PostMessageOptions(partner_ids=[15]),
)
```

## HTML body handling

<!-- atlas: mail/chatter-html-body -->

- **Plain text** is automatically wrapped in `<p>` tags before sending.
- **HTML strings** (already containing tags) are sent as-is.
- An **empty body** raises `OdooValidationError`.

Both methods send `body_is_html=True`. Odoo 18 can still sanitize employee
markup or escape HTML posted by a portal user.

## PostMessageOptions

<!-- atlas: mail/chatter-attachments -->
<!-- atlas: mail/chatter-follower-notifications -->

| Field | Type | Description |
|---|---|---|
| `partner_ids` | `list[int]` | Partners to address directly |
| `attachment_ids` | `list[int]` | IDs of `ir.attachment` records to attach |

## Odoo 19 compatibility

<!-- atlas: mail/message-post-return-and-defaults -->

On Odoo 18, `message_post` returns the new message ID as a plain `int`; on
Odoo 19, it returns a single-element `list[int]` (`[id]`). godoo accepts either
form, so `post_internal_note` and `post_open_message` return a single `int`
message ID.
