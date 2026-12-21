"""Read the field audience manifest produced by TypeScript introspection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

if TYPE_CHECKING:
    from pathlib import Path

Nonempty = Annotated[str, StringConstraints(min_length=1)]


class AudienceEvidence(BaseModel):
    """A potential exposure through one scanned surface."""

    model_config = ConfigDict(strict=True)

    audience: Literal["token-link", "email", "report", "followers", "public"]
    kind: Literal["rendered", "tracked", "download"]
    when: dict[Literal["public"], bool] | None = Field(default=None, exclude_if=lambda value: value is None)
    via: Nonempty
    template_groups: bool = Field(alias="templateGroups")
    field_groups: bool = Field(alias="fieldGroups")

    @model_validator(mode="after")
    def check_exposure(self) -> Self:
        """Require the kind and record condition for this audience."""
        expected = {"public": "download", "followers": "tracked"}.get(self.audience, "rendered")
        if self.audience != "public" and "when" in self.model_fields_set:
            raise ValueError("Unexpected record condition")
        if self.kind != expected or (self.audience == "public" and self.when != {"public": True}):
            raise ValueError("Invalid audience evidence")
        return self


class AudienceCoverage(BaseModel):
    """Surface and QWeb view keys checked by the curated scan."""

    surface: Literal["task-token-page", "mail-template", "qweb-report", "tracking", "public-attachment"]
    views: tuple[Nonempty, ...]


@dataclass(frozen=True)
class FieldAudience:
    """Field lookup result, including the scope of the available evidence."""

    status: Literal["potential-exposure", "no-known-exposure", "not-covered"]
    coverage: AudienceCoverage | tuple[AudienceCoverage, ...] | None = None
    evidence: tuple[AudienceEvidence, ...] = ()


class _Target(BaseModel):
    url: Nonempty
    database: Nonempty
    uuid: Nonempty
    version: Nonempty


class _ModelAudience(BaseModel):
    coverage: AudienceCoverage | Annotated[tuple[AudienceCoverage, ...], Field(min_length=1)]
    fields: dict[str, Annotated[tuple[AudienceEvidence, ...], Field(min_length=1)]]


class AudienceManifest(BaseModel):
    """Private versioned artifact for one Odoo target."""

    model_config = ConfigDict(strict=True)

    schema_version: Annotated[int, Field(alias="schemaVersion", ge=1, le=2)]
    target: _Target
    generated_at: AwareDatetime = Field(alias="generatedAt")
    fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    models: dict[str, _ModelAudience]

    @model_validator(mode="after")
    def check_version(self) -> Self:
        """Keep legacy snapshots limited to task token pages."""
        for entry in self.models.values():
            if self.schema_version == 2:
                if not isinstance(entry.coverage, tuple):
                    raise ValueError("Expected a list of scanned surfaces")
            elif (
                not isinstance(entry.coverage, AudienceCoverage)
                or entry.coverage.surface != "task-token-page"
                or any(item.audience != "token-link" for items in entry.fields.values() for item in items)
            ):
                raise ValueError("Invalid version 1 coverage")
        return self

    @classmethod
    def from_file(cls, path: Path) -> AudienceManifest:
        """Read and validate a manifest without contacting Odoo."""
        return cls.model_validate_json(path.read_bytes(), strict=True)

    def get_field_audience(self, model: str, field: str) -> FieldAudience:
        """Look up a field separately from its native Odoo metadata."""
        entry = self.models.get(model)
        if entry is None:
            return FieldAudience("not-covered")
        evidence = entry.fields.get(field, ())
        return FieldAudience(
            "potential-exposure" if evidence else "no-known-exposure",
            entry.coverage,
            evidence,
        )

    def is_stale(self, current: AudienceManifest) -> bool:
        """Compare against a new scan of the same or a different database."""
        return self.fingerprint != current.fingerprint
