"""Shared audience manifest contract."""

import json

import pytest
from godoo.introspection.audience import AudienceManifest
from pydantic import ValidationError


def test_conditional_download() -> None:
    evidence = {
        "audience": "public",
        "kind": "download",
        "via": "/web/content/<id>",
        "when": {"public": True},
        "templateGroups": False,
        "fieldGroups": False,
    }
    data = {
        "schemaVersion": 2,
        "target": {"url": "https://example.org", "database": "db", "uuid": "fixture", "version": "19.0"},
        "generatedAt": "2026-01-01T00:00:00.000Z",
        "fingerprint": "a" * 64,
        "models": {
            "ir.attachment": {
                "coverage": [{"surface": "public-attachment", "views": []}],
                "fields": {"datas": [evidence]},
            }
        },
    }
    manifest = AudienceManifest.model_validate_json(json.dumps(data))
    result = manifest.get_field_audience("ir.attachment", "datas")
    assert result.evidence[0].when == {"public": True}
    assert result.status == "potential-exposure"
    evidence.pop("when")
    with pytest.raises(ValidationError):
        AudienceManifest.model_validate_json(json.dumps(data))
