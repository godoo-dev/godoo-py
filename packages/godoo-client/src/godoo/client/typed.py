"""Stdlib-only typed-model primitives. Importable without pydantic [typed] extra."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Protocol


class OdooModel(Protocol):
    """Marker protocol for typed Odoo model classes.

    Concrete classes (emitted by Phase 7 codegen) declare:
        __odoo_model__: ClassVar[str] = "res.partner"

    Runtime dispatch in OdooClient.read/search_read keys on
    hasattr(model, "__odoo_model__") — never on isinstance(BaseModel) (D-04).
    """

    __odoo_model__: ClassVar[str]


@dataclass(frozen=True)
class Ref[T]:
    """Typed many2one reference: numeric id + display name.

    ``name`` is ``str | None``: the wire transform sets ``name=None`` when the
    pair carries ``False`` as its name. A name does not prove access to the
    related record: Odoo 18 returns the display name even when a record rule
    hides that record, and reading the ref then raises ``OdooAccessError``.
    See atlas:base/many2one-name-of-hidden-record.
    """

    id: int
    name: str | None
    _target_cls: type | None = field(default=None, compare=False, hash=False, repr=False)
    """Runtime target class; excluded from equality, hash, and repr."""


__all__ = ["OdooModel", "Ref"]
