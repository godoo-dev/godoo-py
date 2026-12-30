# godoo-introspection

Schema discovery and codegen for Odoo models

> **Pre-Alpha:** This package is in early development. The API may change without notice and not all advertised features are implemented yet.

## Install

```bash
pip install godoo-introspection
```

## Quick start

```python
import asyncio
from godoo.client import create_client
from godoo.introspection import Introspector

async def main():
    client = await create_client()
    introspector = Introspector(client)
    schema = await introspector.get_schema("res.partner")
```

## Links

- [Documentation](https://github.com/godoo-dev/godoo-py#readme)
- [GitHub repository](https://github.com/godoo-dev/godoo-py)
- License: LGPL-3.0-or-later

## Field audience

Read the private version 1 or 2 manifest produced by `odoo-introspect
audience-manifest` from TypeScript introspection.

```python
from pathlib import Path

from godoo.introspection.audience import AudienceManifest

manifest = AudienceManifest.from_file(Path("audience.json"))
audience = manifest.get_field_audience("project.task", "description")
for entry in audience.evidence:
    print(entry.audience, entry.kind, entry.via)
```

The lookup returns potential exposure, no known exposure within the scan's
coverage, or an uncovered model. Version 1 has one task token page coverage
object. Version 2 returns a tuple of surfaces for Odoo 18 and 19. These can include task token
pages, mail templates, QWeb reports, tracked changes and anonymous attachment
downloads. For public downloads, `entry.when` is `{"public": True}`. The reader
does not check the record or identify recipients. Upgrade readers before
switching the scanner to version 2. Compare artifacts with
`manifest.is_stale(current_manifest)`.
