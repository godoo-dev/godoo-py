"""Read the field audience manifest produced by TypeScript introspection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

if TYPE_CHECKING:
    from pathlib import Path

Nonempty = Annotated[str, StringConstraints(min_length=1)]


class AudienceEvidence(BaseModel):
    """The view renders a field under the stated token-link conditions."""

    model_config = ConfigDict(strict=True)

    audience: Literal["token-link"]
    kind: Literal["rendered"]
    via: Nonempty
    template_groups: bool = Field(alias="templateGroups")
    field_groups: bool = Field(alias="fieldGroups")


class AudienceCoverage(BaseModel):
    """Surface and QWeb view keys checked by the curated scan."""

    surface: Literal["task-token-page"]
    views: tuple[Nonempty, ...]


@dataclass(frozen=True)
class FieldAudience:
    """Field lookup result, including the scope of the available evidence."""

    status: Literal["potential-exposure", "no-known-exposure", "not-covered"]
    coverage: AudienceCoverage | None = None
    evidence: tuple[AudienceEvidence, ...] = ()


class _Target(BaseModel):
    url: Nonempty
    database: Nonempty
    uuid: Nonempty
    version: Nonempty


class _ModelAudience(BaseModel):
    coverage: AudienceCoverage
    fields: dict[str, Annotated[tuple[AudienceEvidence, ...], Field(min_length=1)]]


class AudienceManifest(BaseModel):
    """Private versioned artifact for one Odoo target."""

    model_config = ConfigDict(strict=True)

    schema_version: Annotated[int, Field(alias="schemaVersion", ge=1, le=1)]
    target: _Target
    generated_at: AwareDatetime = Field(alias="generatedAt")
    fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    models: dict[str, _ModelAudience]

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
