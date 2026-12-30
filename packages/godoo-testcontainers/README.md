# godoo-testcontainers

Docker-based Odoo instances for integration testing

## Install

```bash
pip install godoo-testcontainers
```

## Quick start

```python
import asyncio
from godoo.testcontainers import OdooTestContainer

async def main():
    container = OdooTestContainer(modules=["sale"], properties={})
    started = await container.start()
    # started.client is an authenticated OdooClient
    await started.cleanup()
```

Postgres runs with `fsync`, `synchronous_commit` and `full_page_writes` off, as the
database is disposable. It counts as ready once it accepts TCP connections.

## Links

- [Documentation](https://github.com/godoo-dev/godoo-py#readme)
- [GitHub repository](https://github.com/godoo-dev/godoo-py)
- License: LGPL-3.0-or-later
