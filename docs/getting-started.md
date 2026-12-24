# Getting Started

## Installation

=== "uv"

    ```bash
    uv add godoo-client
    ```

=== "pip"

    ```bash
    pip install godoo-client
    ```

## Configuration

godoo reads connection details from environment variables.  Set these before running your code:

| Variable | Alias | Description |
|---|---|---|
| `ODOO_URL` | | Base URL of the Odoo instance (e.g. `https://mycompany.odoo.com`) |
| `ODOO_DB` | `ODOO_DATABASE` | Database name |
| `ODOO_USER` | `ODOO_USERNAME` | Login username |
| `ODOO_PASSWORD` | | Login password |

```bash
export ODOO_URL=https://mycompany.odoo.com
export ODOO_DB=mycompany
export ODOO_USER=admin
export ODOO_PASSWORD=secret
```

## Creating a client

The fastest way to get started is `create_client`, which reads the environment and authenticates in one call:

```python
from godoo.client import create_client

client = await create_client()
```

For more control, build the config yourself:

```python
from godoo.client import OdooClient, OdooClientConfig

config = OdooClientConfig(
    url="https://mycompany.odoo.com",
    database="mycompany",
    username="admin",
    password="secret",
)
client = OdooClient(config)
await client.authenticate()
```

## CRUD operations

With a model name, `read` requires IDs, `create` requires values, and `write`
requires both. Omitting them raises `OdooValidationError` before any RPC.
An empty ID list or an empty values dictionary still counts as supplied.

### search_read

Fetch records matching a domain with specific fields:

```python
partners = await client.search_read(
    "res.partner",
    [("is_company", "=", True)],
    fields=["name", "email", "phone"],
    limit=10,
    order="name asc",
)
```

### search

<!-- atlas: base/domains-relational-traversal -->

Return only IDs. The domain follows `country_id` to filter by country code.

```python
ids = await client.search("res.partner", [("country_id.code", "=", "ES")])
```

### read

Read specific records by ID:

```python
records = await client.read("res.partner", [1, 2, 3], fields=["name", "email"])
```

### search_count

Count matching records without fetching them:

```python
total = await client.search_count("sale.order", [("state", "=", "sale")])
```

### read_group

<!-- atlas: base/read-group-result-shape -->

There is no dedicated helper, so use `call`. Odoo 18 groups lazily by default:
with several `groupby` fields, only the first one is grouped. Pass `lazy=False`
to get one row per combination, with the record count in `__count`.

```python
rows = await client.call(
    "res.partner",
    "read_group",
    [[("is_company", "=", True)], ["country_id"], ["country_id", "type"]],
    {"lazy": False},
)
```

### create

Create a new record and get its ID back:

```python
partner_id = await client.create("res.partner", {
    "name": "Acme Corp",
    "email": "info@acme.com",
    "is_company": True,
})
```

### write

Update one or more records:

```python
await client.write("res.partner", partner_id, {"phone": "+34 600 000 000"})
```

### unlink

Delete records:

```python
await client.unlink("res.partner", [partner_id])
```

## Documents

<!-- atlas: base/web-document-read-save -->

Use a document when you need nested results or want to save a record and
its lines together. Use `call` or `execute_kw` for custom methods or to control
the exact RPC payload. Separate writes can commit independently.

This example creates a company with a contact. The specification selects
the fields returned by each operation. Use a nested `fields` mapping to
expand a relation. A nested limit can leave some rows with only an ID.

```python
spec = {"name": {}, "child_ids": {"fields": {"name": {}}}}
rows = await client.document_save(
    "res.partner",
    {
        "name": "Northwind",
        "is_company": True,
        "child_ids": {"$commands": [{"op": "create", "values": {"name": "Sam"}}]},
    },
    spec,
    validate=True,
)
company_id = rows[0]["id"]
updated = await client.document_save(
    "res.partner", {"name": "Northwind Ltd"}, spec, record_id=company_id
)
records = await client.document_read("res.partner", company_id, spec)
page = await client.document_search_read("res.partner", [["id", "=", company_id]], spec, limit=1)
print(page["length"], page["records"])
```

`document_read` accepts one ID or a list. Both read methods use the READ
safety level, including raw calls to `web_read` and `web_search_read`.
Each save sends one `web_save` (WRITE), including any nested deletes.
If a line fails, Odoo rolls back the document. Save returns a list of records.

<!-- atlas: base/relations-rpc-commands -->

For One2many and Many2many edits, supply a dictionary containing only
`$commands`. Operations run in list order. IDs are positive integers.

| Operation | Additional keys | Effect |
| --- | --- | --- |
| `create` | `values` | Create and attach a record |
| `update` | `id`, `values` | Change a related record |
| `delete` | `id` | Delete the related record |
| `unlink` | `id` | Remove the link (a cascading One2many can delete the child) |
| `link` | `id` | Attach an existing record |
| `clear` | None | Remove all links |
| `set` | `ids` | Replace the links with this list of IDs |

Each operation uses the `op` key. A `values` dictionary can contain further
relation edits. Malformed commands raise `OdooValidationError`. Other values,
including native command lists, pass through without interpretation.

<!-- atlas: base/introspect-fields-get -->

`await client.document_schema("res.partner", depth=1, detail="full")` returns
`model` and `fields` from the current user's `fields_get`. Basic detail includes
type, relation, required, readonly and selection where available. Full adds
string and help. Depth defaults to zero. At depth one or two, Many2one,
One2many and Many2many fields include nested `fields` up to that level.

Save skips metadata checks by default. With `validate=True`, it reads metadata
once per model as needed before writing. It raises `OdooValidationError` for
unknown fields, fields marked readonly (a conservative check), and commands
on incompatible fields, including inside create and update. Odoo still checks
values, defaults, record existence and access rights.

## Using services

High-level services are available as cached properties on the client:

```python
# Post an internal note
await client.mail.post_internal_note("sale.order", 42, "Reviewed and approved")

# Check if a module is installed
installed = await client.modules.is_module_installed("sale")

# Get a shareable URL for a record
url = await client.urls.get_record_url("sale.order", 42)
```

See the [Services](services/mail.md) section for full documentation of each service.

## Cleanup

Always close the client when you are done:

```python
await client.aclose()
```
