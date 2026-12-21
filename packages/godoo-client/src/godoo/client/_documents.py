"""Per-document metadata and relation command encoding."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from godoo.client.errors import OdooValidationError

if TYPE_CHECKING:
    from godoo.client.client import OdooClient

_X2MANY = {"one2many", "many2many"}
_ATTRIBUTES = ["type", "relation", "required", "readonly", "selection"]


def record_id(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise OdooValidationError("Expected a positive integer record ID")
    return value


class Document:
    """Share fields_get results only within one schema or save operation."""

    def __init__(self, client: OdooClient, detail: str = "basic") -> None:
        if detail not in ("basic", "full"):
            raise OdooValidationError("Expected basic or full detail")
        self.client = client
        self.attributes = _ATTRIBUTES + (["string", "help"] if detail == "full" else [])
        self.cache: dict[str, dict[str, Any]] = {}

    async def fields(self, model: str) -> dict[str, Any]:
        if model not in self.cache:
            self.cache[model] = await self.client.fields_get(model, self.attributes)
        return self.cache[model]

    async def schema(self, model: str, depth: int) -> dict[str, Any]:
        fields = await self.fields(model)
        if not depth:
            return fields
        expanded = {}
        for name, field in fields.items():
            if field.get("relation") and field["type"] in _X2MANY | {"many2one"}:
                field = {**field, "fields": await self.schema(field["relation"], depth - 1)}
            expanded[name] = field
        return expanded

    async def encode(self, values: dict[str, Any], model: str | None) -> dict[str, Any]:
        fields = await self.fields(model) if model is not None else None
        result = {}
        for name, value in values.items():
            commands = isinstance(value, dict) and "$commands" in value
            relation = None
            if fields is not None:
                relation = _validate(fields, name, commands, model)
            if commands:
                if len(value) != 1 or not isinstance(value["$commands"], list):
                    raise OdooValidationError(f"Expected only a $commands list for {name}")
                value = [await self.command(op, relation) for op in value["$commands"]]
            result[name] = value
        return result

    # atlas: base/web-document-read-save
    # atlas: base/relations-rpc-commands
    async def command(self, command: Any, model: str | None) -> list[Any]:
        match command:
            case {"op": "create", "values": dict(values)} if len(command) == 2:
                return [0, 0, await self.encode(values, model)]
            case {"op": "update", "id": target, "values": dict(values)} if len(command) == 3:
                return [1, record_id(target), await self.encode(values, model)]
            case {"op": "delete" | "unlink" | "link" as op, "id": target} if len(command) == 2:
                return [{"delete": 2, "unlink": 3, "link": 4}[op], record_id(target), 0]
            case {"op": "clear"} if len(command) == 1:
                return [5, 0, 0]
            case {"op": "set", "ids": list(ids)} if len(command) == 2:
                return [6, 0, [record_id(i) for i in ids]]
            case _:
                raise OdooValidationError("Invalid relation command or operands")


def _validate(fields: dict[str, Any], name: str, commands: bool, model: str | None) -> str | None:
    if name not in fields:
        raise OdooValidationError(f"Unknown field {model}.{name}")
    field = fields[name]
    if field.get("readonly"):
        raise OdooValidationError(f"Readonly field {model}.{name}")
    if not commands:
        return None
    relation = field.get("relation")
    if field["type"] not in _X2MANY or not isinstance(relation, str) or not relation:
        raise OdooValidationError(f"Expected One2many or Many2many field for {model}.{name}")
    return relation
