"""OdooClient — high-level async client with safety guard."""

from __future__ import annotations

import base64
import contextvars
import logging
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, Final, TypeVar, cast, overload

from godoo.client import _documents
from godoo.client.errors import OdooAuthError, OdooMissingError, OdooSafetyError, OdooValidationError
from godoo.client.rpc import JsonRpcTransport, OdooSessionInfo
from godoo.client.safety import (
    OperationInfo,
    SafetyContext,
    infer_safety_level,
    resolve_safety_context,
)
from godoo.client.typed import OdooModel, Ref

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from godoo.client._pydantic_transform import OdooBaseModel
    from godoo.client.rpc.protocol import Transport
    from godoo.client.services.accounting.service import AccountingService
    from godoo.client.services.attendance.service import AttendanceService
    from godoo.client.services.cdc.service import CdcService
    from godoo.client.services.mail.service import MailService
    from godoo.client.services.modules.module_manager import ModuleManager
    from godoo.client.services.properties.service import PropertiesService
    from godoo.client.services.timesheets.service import TimesheetsService
    from godoo.client.services.urls.service import UrlService

logger = logging.getLogger("godoo.client")

# TypeVar bound to OdooModel Protocol — used for typed read/search_read overloads (D-05).
# OdooModel is imported from the stdlib-only typed module, safe at module load time.
T = TypeVar("T", bound=OdooModel)

# Sentinel — means "no safety context was explicitly set by the caller"


class _UndefinedType:
    """Sentinel type for _UNDEFINED — indicates that no safety context override was set.

    When _safety_context holds this value the client falls back to the config's safety default.
    """


_UNDEFINED: Final = _UndefinedType()

# Module-level ContextVar for ambient RPC context — task-safe (each asyncio task gets its own copy).
# Default is None (not {} — mutable defaults are disallowed by B039); callers treat None as empty.
_ambient_context: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "_ambient_context", default=None
)

# Internal service scopes replace ambient context and pin the authenticated session.
_fixed_rpc_scope: contextvars.ContextVar[
    tuple[object, OdooSessionInfo, tuple[int, str, str], dict[str, Any]] | None
] = contextvars.ContextVar("_fixed_rpc_scope", default=None)


class _OdooContextScope:
    """Sync context manager that sets ambient RPC context for the current task within its block.

    Uses a ``contextvars.ContextVar``, so each asyncio task gets its own copy of the context.
    Tasks spawned via ``asyncio.create_task()`` inside the block inherit the ambient context at
    creation time and retain that copy independently — it is not reset when the block exits.
    """

    def __init__(self, layer: dict[str, Any]) -> None:
        self._layer = layer
        self._token: contextvars.Token[dict[str, Any] | None] | None = None

    def __enter__(self) -> _OdooContextScope:
        current = _ambient_context.get() or {}
        self._token = _ambient_context.set({**current, **self._layer})
        return self

    def __exit__(self, *_: object) -> None:
        if self._token is not None:
            _ambient_context.reset(self._token)
            self._token = None


@dataclass
class OdooClientConfig:
    url: str
    database: str
    username: str
    password: str
    safety: SafetyContext | None = field(default=None)
    timeout: float | None = field(default=None)
    transport_factory: Callable[[OdooClientConfig], Transport] | None = field(default=None)


def _is_model_class(model: Any) -> bool:
    return isinstance(model, type) and hasattr(model, "__odoo_model__")


def _is_model_instance(model: Any) -> bool:
    return not isinstance(model, type) and hasattr(model, "__odoo_model__")


def _validate_typed(target: type[Any], raw: dict[str, Any]) -> Any:
    """Validate a raw Odoo record dict into a typed model, mapping pydantic failures.

    A projected read that omits a field required by the base model (no default) yields a
    raw dict missing that field; pydantic then raises a ``ValidationError``. Convert it to
    the project's typed ``OdooValidationError`` so callers see the documented error contract
    instead of a raw pydantic exception (WR-02). pydantic is imported lazily here to honour
    the never-import-pydantic-at-module-level rule (D-04).

    The ``READ_VALIDATION_CONTEXT`` flag marks the resulting instance as read-built so the
    x2many write guard does not treat read-inherited x2many values as user writes (CR-01).
    """
    from godoo.client._pydantic_transform import READ_VALIDATION_CONTEXT
    from pydantic import ValidationError

    try:
        return target.model_validate(raw, context=READ_VALIDATION_CONTEXT)
    except ValidationError as exc:
        raise OdooValidationError(f"Could not validate {target.__name__} record from Odoo: {exc}") from exc


class OdooClient:
    """Async Odoo client wrapping JsonRpcTransport with safety checks."""

    def __init__(self, config: OdooClientConfig) -> None:
        self._config = config
        if config.transport_factory is not None:
            self._transport: Transport = config.transport_factory(config)
        else:
            self._transport = JsonRpcTransport(config.url, config.database, timeout=config.timeout)
        # _safety_context:
        #   _UNDEFINED  → use config.safety (which may be None)
        #   None        → explicitly disabled
        #   SafetyContext → explicitly set
        self._safety_context: SafetyContext | _UndefinedType | None = _UNDEFINED

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    async def authenticate(self) -> OdooSessionInfo:
        return await self._transport.authenticate(self._config.username, self._config.password)

    def is_authenticated(self) -> bool:
        """Report local session presence without checking server liveness."""
        return self._transport.session is not None

    def get_session(self) -> OdooSessionInfo | None:
        """Return the local session, or None before authentication and after logout."""
        return self._transport.session

    # ------------------------------------------------------------------
    # Safety
    # ------------------------------------------------------------------

    def set_safety_context(self, ctx: SafetyContext | None) -> None:
        self._safety_context = ctx

    def _effective_safety(self) -> SafetyContext | None:
        if self._safety_context is _UNDEFINED:
            return resolve_safety_context(self._config.safety, undefined=False)
        # Explicitly set by set_safety_context() — _UndefinedType branch already returned above
        assert not isinstance(self._safety_context, _UndefinedType)
        return resolve_safety_context(self._safety_context, undefined=False)

    async def _guard(self, op: OperationInfo) -> None:
        """Check safety; raise OdooSafetyError if denied."""
        if op.level == "READ":
            return
        ctx = self._effective_safety()
        if ctx is None:
            return
        allowed = await ctx.confirm(op)
        if not allowed:
            raise OdooSafetyError(
                f"Operation '{op.name}' on '{op.model}' was blocked by safety guard",
                operation=op,
            )

    # ------------------------------------------------------------------
    # Core call
    # ------------------------------------------------------------------

    async def call(
        self,
        model: str,
        method: str,
        args: list[Any],
        kwargs: dict[str, Any],
    ) -> Any:
        if not self.is_authenticated():
            raise OdooAuthError("Client not authenticated. Call authenticate() first.")

        level = infer_safety_level(method)
        op = OperationInfo(
            name=method,
            level=level,
            model=model,
            description=f"{model}.{method}",
        )
        await self._guard(op)
        fixed = _fixed_rpc_scope.get()
        if fixed is not None and fixed[0] is self:
            session = self.get_session()
            if session is not fixed[1] or (session.uid, session.db, session.session_id) != fixed[2]:
                raise OdooAuthError("Authentication changed during a scoped operation; discover properties again.")
            kwargs = {**kwargs, "context": deepcopy(fixed[3])}
            return await self._transport.call(model, method, args, kwargs)
        # Merge ambient context (from with_context block) with explicit per-call context (explicit wins)
        ambient = _ambient_context.get() or {}
        if ambient or "context" in kwargs:
            merged_ctx = {**ambient, **kwargs.get("context", {})}
            if merged_ctx:
                kwargs = {**kwargs, "context": merged_ctx}
        return await self._transport.call(model, method, args, kwargs)

    @staticmethod
    def _capture_context(context: dict[str, Any] | None = None) -> dict[str, Any]:
        return deepcopy({**(_ambient_context.get() or {}), **(context or {})})

    async def _call_with_context(
        self,
        model: str,
        method: str,
        args: list[Any],
        kwargs: dict[str, Any],
        *,
        context: dict[str, Any],
        session: OdooSessionInfo,
        identity: tuple[int, str, str],
    ) -> Any:
        token = _fixed_rpc_scope.set((self, session, identity, context))
        try:
            return await self.call(model, method, args, kwargs)
        finally:
            _fixed_rpc_scope.reset(token)

    # ------------------------------------------------------------------
    # CRUD helpers
    # ------------------------------------------------------------------

    async def search(
        self,
        model: str,
        domain: list[Any] | None = None,
        **kwargs: Any,
    ) -> list[int]:
        return cast("list[int]", await self.call(model, "search", [domain or []], kwargs))

    @overload
    async def read(self, ref: Ref[T]) -> T: ...

    @overload
    async def read(self, refs: list[Ref[T]]) -> list[T]: ...

    @overload
    async def read(
        self,
        model: type[T],
        ids: int | list[int],
        fields: list[str] | None = None,
        **kwargs: Any,
    ) -> list[T]: ...

    @overload
    async def read(
        self,
        model: str,
        ids: int | list[int],
        fields: list[str] | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]: ...

    async def read(  # type: ignore[misc]
        self,
        model: Any,
        ids: int | list[int] | None = None,
        fields: list[str] | None = None,
        **kwargs: Any,
    ) -> Any:
        if isinstance(model, Ref):
            return (await self._resolve_refs([model]))[0]
        if isinstance(model, list):
            if not all(isinstance(item, Ref) for item in model):
                raise OdooValidationError("read expects a list of Ref objects")
            return await self._resolve_refs(model)

        if ids is None:
            raise OdooValidationError("read requires ids for a model name or class")
        id_list = [ids] if isinstance(ids, int) else ids

        if _is_model_class(model):
            return await self._read_typed(cast("type[Any]", model), id_list, fields, kwargs)
        if not isinstance(model, str):
            raise OdooValidationError("read expects a model name, model class, Ref or list of Refs")

        # str path — UNCHANGED from v1.0 (TYPED-04 regression invariant)
        if fields is not None:
            kwargs["fields"] = fields
        return cast("list[dict[str, Any]]", await self.call(model, "read", [id_list], kwargs))

    async def _resolve_refs(self, refs: list[Ref[Any]]) -> list[Any]:
        # A resolvable Ref must carry an actual Odoo-typed target model. A bare/untyped
        # field yields _target_cls=None, and Ref[object] yields _target_cls=object — both
        # lack __odoo_model__ and would otherwise route the class object into the str RPC
        # path as a model name (CR-02). Reject them up front with a typed error (D-03).
        bad = [r for r in refs if not _is_model_class(r._target_cls)]
        if bad:
            raise OdooValidationError(
                f"Cannot resolve Ref(id={bad[0].id}): target {bad[0]._target_cls!r} "
                "is not a typed Odoo model (came from an untyped or Ref[object] field)."
            )
        # Group by target class, preserving insertion order within each group (D-02)
        groups: dict[type[Any], list[int]] = defaultdict(list)
        for r in refs:
            assert r._target_cls is not None
            if r.id not in groups[r._target_cls]:
                groups[r._target_cls].append(r.id)
        # Fire one read() per distinct target model (batched)
        fetched: dict[tuple[type[Any], int], Any] = {}
        for target_cls, target_ids in groups.items():
            results = await self.read(target_cls, target_ids)
            for record in results:
                fetched[(target_cls, record.id)] = record
        # Stitch back in input order. Odoo 18 leaves out ids deleted between snapshot and
        # resolve, so a requested id may be absent from `fetched` — surface that as a typed
        # error, not a bare KeyError (CR-01). An existing id hidden by a record rule does
        # not reach this point on Odoo 18: the read() above raises OdooAccessError instead.
        # atlas: base/read-deleted-and-rule-hidden-ids
        ordered: list[Any] = []
        for r in refs:
            assert r._target_cls is not None  # narrowed by the __odoo_model__ guard above
            record = fetched.get((r._target_cls, r.id))
            if record is None:
                raise OdooMissingError(
                    f"Ref(id={r.id}) on {r._target_cls.__name__} could not be resolved "
                    "— the record was not returned by Odoo (deleted or access-restricted)."
                )
            ordered.append(record)
        return ordered

    async def _read_typed(
        self, typed_model: type[Any], id_list: list[int], fields: list[str] | None, kwargs: dict[str, Any]
    ) -> list[Any]:
        try:
            from godoo.client._pydantic_transform import derive_partial_model
        except ModuleNotFoundError as exc:
            raise OdooValidationError(
                "Typed reads require 'pydantic'. Install with: pip install 'godoo-client[typed]'"
            ) from exc
        odoo_name: str = typed_model.__odoo_model__
        target: type[Any] = typed_model
        if fields is not None:
            # read() always returns id from Odoo regardless of fields — no injection needed.
            kwargs["fields"] = fields
            try:
                target = derive_partial_model(typed_model, fields)
            except ValueError as exc:
                raise OdooValidationError(str(exc)) from exc
        raw = cast("list[dict[str, Any]]", await self.call(odoo_name, "read", [id_list], kwargs))
        return [_validate_typed(target, r) for r in raw]

    @overload
    async def search_read(
        self,
        model: type[T],
        domain: list[Any] | None = None,
        *,
        fields: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        order: str | None = None,
        **kwargs: Any,
    ) -> list[T]: ...

    @overload
    async def search_read(
        self,
        model: str,
        domain: list[Any] | None = None,
        *,
        fields: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        order: str | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]: ...

    async def search_read(
        self,
        model: str | type[T],
        domain: list[Any] | None = None,
        *,
        fields: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        order: str | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]] | list[T]:
        if fields is not None:
            kwargs["fields"] = fields
        if limit is not None:
            kwargs["limit"] = limit
        if offset is not None:
            kwargs["offset"] = offset
        if order is not None:
            kwargs["order"] = order

        if not isinstance(model, str):
            if not _is_model_class(model):
                raise OdooValidationError("search_read expects a model name or model class")
            try:
                from godoo.client._pydantic_transform import derive_partial_model
            except ModuleNotFoundError as exc:
                raise OdooValidationError(
                    "Typed reads require 'pydantic'. Install with: pip install 'godoo-client[typed]'"
                ) from exc
            typed_model = cast("type[Any]", model)
            odoo_name: str = typed_model.__odoo_model__
            if fields is not None:
                # Odoo 18 returns 'id' even when it is not requested. It is listed here so the
                # derived partial model always declares it.
                # Use dict.fromkeys to deduplicate while preserving order (id first).
                # atlas: base/read-empty-relations-and-id
                effective_fields = list(dict.fromkeys(["id", *fields]))
                kwargs["fields"] = effective_fields
                try:
                    target: type[Any] = derive_partial_model(typed_model, effective_fields)
                except ValueError as exc:
                    raise OdooValidationError(str(exc)) from exc
            else:
                target = typed_model
            raw = cast("list[dict[str, Any]]", await self.call(odoo_name, "search_read", [domain or []], kwargs))
            return cast("list[T]", [_validate_typed(target, r) for r in raw])

        # str path — UNCHANGED from v1.0 (TYPED-04 regression invariant)
        return cast("list[dict[str, Any]]", await self.call(model, "search_read", [domain or []], kwargs))

    async def search_count(self, model: str, domain: list[Any] | None = None, **kwargs: Any) -> int:
        return cast("int", await self.call(model, "search_count", [domain or []], kwargs))

    def with_context(self, **kwargs: Any) -> _OdooContextScope:
        """Return a sync context manager that merges kwargs into every RPC call made in the
        current task within its block.

        The ambient context is stored in a ``contextvars.ContextVar``.  Tasks created via
        ``asyncio.create_task()`` inside the block inherit a copy of the ambient context per
        standard ``ContextVar`` semantics — that copy is independent of the block and is not
        reset when the block exits.
        """
        return _OdooContextScope(kwargs)

    async def iter_search_read(
        self,
        model: str,
        domain: list[Any] | None = None,
        *,
        fields: list[str] | None = None,
        batch_size: int = 500,
        limit: int | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Async generator yielding records via keyset (id-cursor) pagination.

        Always orders by id ascending; does not accept a custom order parameter.
        Injects 'id' into fetched fields internally for cursor advancement;
        strips it from yielded records if the caller did not request it.
        """
        base_domain = list(domain or [])
        last_id = 0
        yielded = 0
        # Always fetch id for cursor advancement; strip later if not requested by caller
        caller_requested_id = fields is None or "id" in fields
        fetch_fields = fields if fields is None else list(dict.fromkeys(["id", *list(fields)]))

        while True:
            page_domain = [*base_domain, ("id", ">", last_id)]
            remaining = (limit - yielded) if limit is not None else None
            fetch_size = min(batch_size, remaining) if remaining is not None else batch_size

            batch = await self.search_read(
                model,
                page_domain,
                fields=fetch_fields,
                limit=fetch_size,
                order="id",
                **kwargs,
            )
            if not batch:
                break

            for record in batch:
                if not caller_requested_id:
                    record = {k: v for k, v in record.items() if k != "id"}
                yield record
                yielded += 1
                if limit is not None and yielded >= limit:
                    return

            if len(batch) < fetch_size:
                break
            last_id = batch[-1]["id"]

    async def document_read(
        self, model: str, ids: int | list[int], specification: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Read records with a nested field specification (READ). See atlas:base/web-document-read-save."""
        targets = ids if isinstance(ids, list) else [ids]
        if not targets:
            raise OdooValidationError("Expected at least one record ID")
        args = [[_documents.record_id(i) for i in targets]]
        return cast("list[dict[str, Any]]", await self.call(model, "web_read", args, {"specification": specification}))

    async def document_search_read(
        self, model: str, domain: list[Any], specification: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """Return length and records (READ). Pass limit, offset or order as keywords.

        See atlas:base/web-document-read-save.
        """
        kwargs.update(domain=domain, specification=specification)
        return cast("dict[str, Any]", await self.call(model, "web_search_read", [], kwargs))

    async def document_save(
        self,
        model: str,
        values: dict[str, Any],
        specification: dict[str, Any],
        *,
        record_id: int | None = None,
        validate: bool = False,
    ) -> list[dict[str, Any]]:
        """Create or update one document and return the requested records.

        Prefer this to separate call or execute_kw writes for a record and its lines.
        Use {"$commands": [{"op": "link", "id": 7}]} for relation edits. One
        web_save (WRITE) includes every edit, even nested deletes. With validate=True,
        fields_get checks field names, readonly flags and command targets first.
        Invalid commands and failed local checks raise OdooValidationError.

        See atlas:base/web-document-read-save.
        """
        ids = [] if record_id is None else [_documents.record_id(record_id)]
        payload = await _documents.Document(self).encode(values, model if validate else None)
        result = await self.call(model, "web_save", [ids, payload], {"specification": specification})
        return cast("list[dict[str, Any]]", result)

    async def document_schema(self, model: str, *, depth: int = 0, detail: str = "basic") -> dict[str, Any]:
        """Return model and fields from fields_get, expanding up to two relation levels.

        Basic includes type, relation, required, readonly and selection where available.
        Full adds string and help. Invalid options raise OdooValidationError.
        See atlas:base/introspect-fields-get.
        """
        if isinstance(depth, bool) or not isinstance(depth, int) or not 0 <= depth <= 2:
            raise OdooValidationError("Expected integer depth from 0 to 2")
        return {"model": model, "fields": await _documents.Document(self, detail).schema(model, depth)}

    async def fields_get(self, model: str, attributes: list[str] | None = None) -> dict[str, Any]:
        """Return field metadata keyed by technical name.

        A field the user may not access is left out without an error, so a
        missing name does not show that the field does not exist.

        See atlas:base/introspect-fields-get and atlas:base/fields-get-omits-restricted-fields.
        """
        kw: dict[str, Any] = {}
        if attributes is not None:
            kw["attributes"] = attributes
        return cast("dict[str, Any]", await self.call(model, "fields_get", [], kw))

    async def ref(self, xml_id: str) -> int:
        """Resolve an external ID (module.name) to a numeric record id.

        Raises OdooValidationError for malformed xml_id.
        Raises OdooMissingError when the xml_id is not found.
        """
        parts = xml_id.split(".", 1)
        if len(parts) != 2:
            raise OdooValidationError(f"Invalid XML ID format (expected 'module.name'): {xml_id!r}")
        module, name = parts
        records = await self.search_read(
            "ir.model.data",
            [("module", "=", module), ("name", "=", name)],
            fields=["res_id"],
        )
        if not records:
            raise OdooMissingError(f"XML ID not found: {xml_id!r}")
        return cast("int", records[0]["res_id"])

    async def execute_kw(
        self,
        model: str,
        method: str,
        args: list[Any],
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Raw RPC passthrough for non-standard Odoo methods.

        Routes through call() so the safety guard still classifies and gates it.
        """
        return await self.call(model, method, args, kwargs or {})

    async def read_binary(self, model: str, record_id: int, field: str) -> bytes:
        """Fetch a binary field and return decoded bytes.

        Returns b"" when the field is unset (Odoo 18 returns False for empty binary fields).
        Raises OdooMissingError when the record does not exist, and OdooAccessError when a
        record rule hides it.

        See atlas:base/field-types-binary-empty-false and atlas:base/read-deleted-and-rule-hidden-ids.
        """
        records = await self.read(model, record_id, fields=[field])
        if not records:
            raise OdooMissingError(f"Record {model}:{record_id} not found")
        raw = records[0].get(field)
        if raw is False or raw is None:
            return b""
        # atlas: base/field-types-taxonomy
        try:
            return base64.b64decode(raw)
        except (ValueError, TypeError) as exc:
            raise OdooValidationError(f"Binary field {field!r} on {model}:{record_id} is not valid base64") from exc

    @overload
    async def create(self, instance: OdooBaseModel) -> int: ...

    @overload
    async def create(self, model: str, values: dict[str, Any], **kwargs: Any) -> int: ...

    @overload
    async def create(self, model: str, values: list[dict[str, Any]], **kwargs: Any) -> list[int]: ...

    async def create(  # type: ignore[misc]
        self,
        model: Any,
        values: Any = None,
        **kwargs: Any,
    ) -> int | list[int]:
        """Create one or more records.

        Typed path: pass an OdooBaseModel instance — returns new record id (int).
        Dict path: pass model str + single dict → int; list of dicts → list[int].
        Raises OdooValidationError locally if the list is empty (no RPC call made).
        """
        if _is_model_instance(model):
            try:
                from godoo.client._pydantic_transform import _serialize_for_write
            except ModuleNotFoundError as exc:
                raise OdooValidationError(
                    "Typed writes require 'pydantic'. Install with: pip install 'godoo-client[typed]'"
                ) from exc
            payload = _serialize_for_write(model)
            return cast("int", await self.call(model.__odoo_model__, "create", [payload], kwargs))
        if not isinstance(model, str) or values is None:
            raise OdooValidationError("create expects a model instance or a model name and values")
        if isinstance(values, list):
            if not values:
                raise OdooValidationError("Cannot create with empty list of values")
            return cast("list[int]", await self.call(model, "create", [values], kwargs))
        return cast("int", await self.call(model, "create", [values], kwargs))

    @overload
    async def write(self, instance: OdooBaseModel) -> bool: ...

    @overload
    async def write(
        self,
        model: str,
        ids: int | list[int],
        values: dict[str, Any],
        **kwargs: Any,
    ) -> bool: ...

    async def write(  # type: ignore[misc]
        self,
        model: Any,
        ids: Any = None,
        values: Any = None,
        **kwargs: Any,
    ) -> bool:
        if _is_model_instance(model):
            if model.id is None:
                raise OdooValidationError(
                    f"Cannot write {model.__odoo_model__!r}: instance.id is None (record not yet created)."
                )
            try:
                from godoo.client._pydantic_transform import _serialize_for_write
            except ModuleNotFoundError as exc:
                raise OdooValidationError(
                    "Typed writes require 'pydantic'. Install with: pip install 'godoo-client[typed]'"
                ) from exc
            payload = _serialize_for_write(model)
            return cast("bool", await self.call(model.__odoo_model__, "write", [[model.id], payload], kwargs))
        if not isinstance(model, str) or ids is None or values is None:
            raise OdooValidationError("write expects a model instance or a model name, ids and values")
        if isinstance(ids, int):
            ids = [ids]
        return cast("bool", await self.call(model, "write", [ids, values], kwargs))

    async def unlink(self, model: str, ids: int | list[int], **kwargs: Any) -> bool:
        if isinstance(ids, int):
            ids = [ids]
        return cast("bool", await self.call(model, "unlink", [ids], kwargs))

    # ------------------------------------------------------------------
    # Service accessors (lazy, cached)
    # ------------------------------------------------------------------

    @cached_property
    def mail(self) -> MailService:
        from godoo.client.services.mail.service import MailService

        return MailService(self)

    @cached_property
    def modules(self) -> ModuleManager:
        from godoo.client.services.modules.module_manager import ModuleManager

        return ModuleManager(self)

    @cached_property
    def attendance(self) -> AttendanceService:
        from godoo.client.services.attendance.service import AttendanceService

        return AttendanceService(self)

    @cached_property
    def timesheets(self) -> TimesheetsService:
        from godoo.client.services.timesheets.service import TimesheetsService

        return TimesheetsService(self)

    @cached_property
    def accounting(self) -> AccountingService:
        from godoo.client.services.accounting.service import AccountingService

        return AccountingService(self)

    @cached_property
    def urls(self) -> UrlService:
        from godoo.client.services.urls.service import UrlService

        return UrlService(self)

    @cached_property
    def properties(self) -> PropertiesService:
        from godoo.client.services.properties.service import PropertiesService

        return PropertiesService(self)

    @cached_property
    def cdc(self) -> CdcService:
        from godoo.client.services.cdc.service import CdcService

        return CdcService(self)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def logout(self) -> None:
        self._transport.logout()

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> OdooClient:
        """Authenticate and return self — enables `async with OdooClient(config) as client:`."""
        await self.authenticate()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Close the transport on exit — always called regardless of exception.

        If aclose() raises and the block body also raised, the body exception is preserved:
        the close failure is logged as a warning rather than propagated over the original error.
        If aclose() raises on a clean exit (no body exception), it is re-raised as normal.
        """
        try:
            await self.aclose()
        except Exception:
            if exc_val is None:
                raise
            logger.warning("aclose() failed during __aexit__; preserving the original exception", exc_info=True)
