"""Definition-aware property codecs; RPC values and patch inputs are distinct."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from .types import PropertyDefinition, PropertyLookupError, PropertyOption, PropertyOptions, PropertyValueError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

KINDS = frozenset(
    {"boolean", "integer", "float", "char", "date", "datetime", "many2one", "many2many", "selection", "tags"}
)


def parse_definitions(raw: Any) -> tuple[PropertyDefinition, ...]:
    if raw is False or raw is None:
        return ()
    if not isinstance(raw, list):
        raise PropertyValueError("Expected a list of property definitions.")
    definitions = []
    seen: set[str] = set()
    for entry in raw:
        definition = _parse_definition(entry, seen)
        definitions.append(definition)
        seen.add(definition.id)
    return tuple(definitions)


def _parse_definition(entry: Any, seen: set[str]) -> PropertyDefinition:
    if not isinstance(entry, dict):
        raise PropertyValueError("Malformed property definition.")
    name, label, kind = entry.get("name"), entry.get("string"), entry.get("type")
    if not isinstance(name, str) or not name or name in seen:
        raise PropertyValueError(f"Missing or duplicate property ID {name!r}.")
    if not isinstance(label, str) or not isinstance(kind, str):
        raise PropertyValueError(f"Missing label/type for property {name!r}.")
    comodel = entry.get("comodel") or None
    if comodel is not None and not isinstance(comodel, str):
        raise PropertyValueError(f"Malformed comodel for property {name!r}.")
    if kind in ("many2one", "many2many") and not comodel:
        raise PropertyValueError(f"Missing comodel for property {name!r}.")
    return PropertyDefinition(name, label, kind, comodel, PropertyOptions(_parse_options(entry, name, kind)))


def _parse_options(entry: dict[str, Any], name: str, kind: str) -> tuple[PropertyOption, ...]:
    if kind not in ("selection", "tags"):
        return ()
    size = 2 if kind == "selection" else 3
    options = []
    option_ids = set()
    for option in entry.get(kind) or []:
        if not isinstance(option, (list, tuple)) or len(option) != size:
            raise PropertyValueError(f"Malformed option for property {name!r}.")
        oid, text = option[:2]
        if not isinstance(oid, str) or not oid or oid in option_ids or not isinstance(text, str):
            raise PropertyValueError(f"Missing or duplicate option ID for property {name!r}.")
        color = option[2] if kind == "tags" else None
        if color is not None and type(color) is not int:
            raise PropertyValueError(f"Malformed tag color for property {name!r}.")
        options.append(PropertyOption(oid, text, color))
        option_ids.add(oid)
    return tuple(options)


def value_for(
    definition: PropertyDefinition,
    value: Any,
    *,
    reading: bool = False,
    operation: Literal["create", "write"] = "write",
) -> Any:
    """Return normalized Python values (reading) or validated value-only wire values."""
    kind = definition.type
    if kind not in KINDS:
        raise PropertyValueError(f"Unsupported property kind {kind!r} for {definition.id!r}.")
    if value is None or value is False:
        if kind == "boolean":
            return False
        if kind in ("many2many", "tags"):
            return []
        if reading:
            return None
        # Odoo 19 ignores a write whose only change is 0 to false, so clear numbers with null.
        # On create, null asks for the default instead.
        if operation == "write" and kind in ("integer", "float"):
            return None
        return False
    if reading:
        value = _from_display(kind, value)
    if not _VALIDATORS[kind](definition, value):
        raise PropertyValueError(f"Invalid {kind} value {value!r} for property {definition.id!r}.")
    return value


def _from_display(kind: str, value: Any) -> Any:
    if kind == "many2one" and _display_pair(value):
        return value[0]
    if kind == "many2many" and isinstance(value, list):
        return [item[0] if _display_pair(item) else item for item in value]
    return value


def _valid_iso(parse: Callable[[str], object], value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parse(value)
    except ValueError:
        return False
    return True


def _positive_id(value: Any) -> bool:
    return type(value) is int and value > 0


_VALIDATORS: dict[str, Callable[[PropertyDefinition, Any], bool]] = {
    "boolean": lambda _d, v: type(v) is bool,
    "integer": lambda _d, v: type(v) is int,
    "float": lambda _d, v: type(v) in (int, float) and math.isfinite(v),
    "char": lambda _d, v: isinstance(v, str),
    "date": lambda _d, v: _valid_iso(date.fromisoformat, v),
    "datetime": lambda _d, v: _valid_iso(datetime.fromisoformat, v),
    "many2one": lambda _d, v: _positive_id(v),
    "many2many": lambda _d, v: isinstance(v, list) and all(_positive_id(item) for item in v),
    "selection": lambda d, v: isinstance(v, str) and v in d.options,
    "tags": lambda d, v: isinstance(v, list) and all(isinstance(item, str) and item in d.options for item in v),
}


def _display_pair(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and type(value[0]) is int
        and value[0] > 0
        and (isinstance(value[1], str) or value[1] is None or value[1] is False)
    )


def decode_values(raw: Any, definitions: Mapping[str, PropertyDefinition]) -> dict[str, Any]:
    if raw is None or raw is False:
        raw = []
    if not isinstance(raw, list):
        raise PropertyValueError("Expected a list of properties from Odoo.")
    result = {}
    seen: set[str] = set()
    for entry in raw:
        name = _read_entry_name(entry, definitions, seen)
        seen.add(name)
        definition = definitions[name]
        if definition.type != "separator":
            result[name] = _decode_entry(entry, definition)
    for name, definition in definitions.items():
        if name not in seen and definition.type != "separator":
            raise PropertyValueError(f"Property {name!r} missing from the server read.")
    return result


def _read_entry_name(entry: Any, definitions: Mapping[str, PropertyDefinition], seen: set[str]) -> str:
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
        raise PropertyValueError("Malformed property read entry.")
    name: str = entry["name"]
    if name in seen or name not in definitions:
        raise PropertyValueError(f"Duplicate or unexpected property ID {name!r} in read.")
    return name


def _decode_entry(entry: dict[str, Any], definition: PropertyDefinition) -> Any:
    name = definition.id
    if entry.get("type") != definition.type or (entry.get("comodel") or None) != definition.comodel:
        raise PropertyValueError(f"Property metadata changed during read for {name!r}.")
    # Odoo 19 can omit unset values. Only booleans distinguish omission from a supplied False.
    if definition.type == "boolean" and "value" not in entry:
        return None
    return value_for(definition, entry.get("value"), reading=True)


def encode_values(
    values: Mapping[str, Any],
    definitions: Mapping[str, PropertyDefinition],
    *,
    operation: Literal["create", "write"] = "write",
) -> dict[str, Any]:
    return {name: value_for(definitions[name], value, operation=operation) for name, value in values.items()}


def patch_values(changes: Iterable[tuple[str, Any]], definitions: Mapping[str, PropertyDefinition]) -> dict[str, Any]:
    """Validate sparse technical-ID changes, preserving None until final encoding."""
    result = {}
    for name, value in changes:
        if name not in definitions:
            raise PropertyLookupError(f"Unknown property ID or alias {name!r}.")
        if name in result:
            raise PropertyValueError(f"Property {name!r} selected twice in one patch.")
        definition = definitions[name]
        if value is False and definition.type != "boolean":
            raise PropertyValueError(f"False is not a {definition.type} patch value; use None to clear.")
        result[name] = None if value is None else value_for(definition, value)
    return result


def legacy_values(raw: Any) -> dict[str, Any]:
    """Normalize inline read metadata, allowing historical untyped scalar inputs."""
    if not isinstance(raw, list):
        raise PropertyValueError("Expected a list of property dictionaries.")
    result = {}
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
            raise PropertyValueError("Malformed property entry.")
        name = entry["name"]
        if name in result:
            raise PropertyValueError(f"Duplicate property ID {name!r}.")
        if entry.get("type") == "separator":
            continue
        has_value = "value" in entry
        value = entry.get("value")
        if "type" in entry:
            definition = parse_definitions([{**entry, "string": entry.get("string", name)}])[0]
            if not has_value or value is False:
                # Odoo 19 omits `value` for properties that were never set; preserve explicit False too.
                result[name] = value_for(definition, None, operation="create")
            else:
                result[name] = value_for(definition, value_for(definition, value, reading=True), operation="write")
        else:
            if value is not None and type(value) not in (str, int, float, bool):
                raise PropertyValueError(f"Property {name!r} needs type metadata for non-scalar values.")
            if type(value) is float and not math.isfinite(value):
                raise PropertyValueError(f"Nonfinite property value for {name!r}.")
            result[name] = False if value is None else value
    return result
