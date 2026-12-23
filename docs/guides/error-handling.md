# Error Handling

godoo provides a structured error hierarchy so you can catch specific failure
types and handle them appropriately.

## Error hierarchy

```
OdooError
├── OdooRpcError (code, raw)
│   ├── OdooAuthError
│   ├── OdooNetworkError
│   │   └── OdooTimeoutError
│   ├── OdooValidationError
│   ├── OdooAccessError
│   └── OdooMissingError
└── OdooSafetyError (local, not RPC)
```

## RPC errors

Use `str(error)` or `error.to_json()["message"]` for display. Both prefer
`error.human_message`: the server's `data.message`, then `data.arguments`
as a whole string or the first item of a list. If neither supplies nonblank
text, `human_message` is `None` and the display uses the top-level message
or `Unknown RPC error`.

Display text replaces absolute POSIX, Windows drive and UNC paths with
`<server-path>`. This includes `file://` URLs. Bare paths are matched as
tokens, so paths with spaces may be only partly hidden unless quoted.
Web URLs, relative paths and slashes within words stay readable.
The optional `code` identifies the RPC error. Only `error.raw` exposes the
original fault data, which can include a private `debug` traceback.

### OdooAuthError

Raised when authentication fails or the session expires:

```python
from godoo.client import OdooAuthError

try:
    await client.authenticate()
except OdooAuthError:
    print("Bad credentials or session expired")
```

### OdooValidationError

Maps to Odoo's `ValidationError` and `UserError`.  Commonly raised when
business rules are violated:

```python
from godoo.client import OdooValidationError

try:
    await client.write("sale.order", 42, {"state": "invalid"})
except OdooValidationError as e:
    print(f"Validation failed: {e}")
```

### OdooAccessError

ACL or record rule violation:

```python
from godoo.client import OdooAccessError

try:
    await client.read("hr.employee", [1], fields=["name"])
except OdooAccessError:
    print("Insufficient permissions")
```

On Odoo 18, one record hidden by a record rule fails the whole `read`, even when
the other IDs are readable. `search` returns only the IDs the user may see.

<!-- atlas: base/read-deleted-and-rule-hidden-ids -->

### OdooMissingError

The requested record does not exist:

```python
from godoo.client import OdooMissingError

try:
    await client.write("res.partner", 999999, {"name": "Acme"})
except OdooMissingError:
    print("Record not found")
```

`read` with IDs does not raise this error for a deleted record. Odoo 18 leaves the
record out of the result, so the list can be shorter than the IDs you passed.
Resolving a `Ref` and `read_binary` do raise `OdooMissingError` when the record is
not returned.

<!-- atlas: base/read-deleted-and-rule-hidden-ids -->

### OdooNetworkError / OdooTimeoutError

Connection failures and timeouts:

```python
from godoo.client import OdooNetworkError, OdooTimeoutError

try:
    partners = await client.search_read("res.partner", [])
except OdooTimeoutError:
    print("Request timed out")
except OdooNetworkError:
    print("Could not reach Odoo server")
```

## OdooSafetyError

Raised locally when a [safety guard](safety-guards.md) blocks an operation.
No network call is made:

```python
from godoo.client import OdooSafetyError

try:
    await client.unlink("res.partner", [1])
except OdooSafetyError as e:
    print(f"Blocked: {e.operation.description}")
```

## Structured output with to_json()

Every error supports `to_json()` for logging or API responses:

```python
try:
    await client.authenticate()
except OdooAuthError as e:
    print(e.to_json())
    # {"error": "AUTH_ERROR", "message": "Authentication failed", "human_message": None, ...}
```

## RPC error classification

When Odoo returns an error, godoo classifies it in two steps:

1. **Check `exception_type`** in the response -- maps directly to `ValidationError`,
   `AccessError`, `MissingError`, etc.
2. **Fall back to `data.name`** -- Odoo 18 puts the exception class here, for example
   `odoo.exceptions.AccessError`

<!-- atlas: base/errors-rpc-standard-exception-context -->

This two-step approach classifies structured faults; runtime compatibility requires version-specific proof.

## Common patterns

### Retry on network errors

```python
import asyncio
from godoo.client import OdooNetworkError

async def resilient_read(client, model, ids, retries=3):
    for attempt in range(retries):
        try:
            return await client.read(model, ids)
        except OdooNetworkError:
            if attempt == retries - 1:
                raise
            await asyncio.sleep(2 ** attempt)
```

### Catch-all with specifics

```python
from godoo.client import OdooError, OdooAuthError, OdooValidationError

try:
    await client.create("sale.order", values)
except OdooAuthError:
    await client.authenticate()  # re-auth and retry
except OdooValidationError as e:
    log.warning("Business rule violated: %s", e)
except OdooError as e:
    log.error("Unexpected Odoo error: %s", e.to_json())
```
