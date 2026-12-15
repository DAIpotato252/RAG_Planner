"""Catalog loader and CatalogSnapshot tests (T4).

Covers: initial empty versioned catalogs, unknown-preserving fixture items,
negative controls (duplicate id, unknown fields, bad enums, negative price,
inverted range, malformed unknown, invalid versions), deterministic snapshot
build, committed snapshot equality, byte-level JSON round-trip and tamper
detection.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from app.schemas.catalogs import (
    CatalogBundle,
    CatalogSnapshot,
    compute_content_digest,
    snapshot_from_json,
    snapshot_to_json,
)
from app.schemas.common import Confidence, ValueStatus
from app.services.catalog_loader import (
    CatalogLoadError,
    build_catalog_snapshot,
    load_catalog_snapshot,
    load_catalog_snapshot_json,
    load_catalogs,
    load_hardware_catalog,
    load_models_catalog,
    load_pricing_catalog,
    load_yaml_mapping,
    snapshot_path,
    write_catalog_snapshot,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "catalog_fixture"
CATALOG_NAMES = ("models", "hardware", "pricing")
SEMVER = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$"


@pytest.fixture(scope="module")
def committed_snapshot() -> CatalogSnapshot:
    return load_catalog_snapshot(PROJECT_ROOT)


@pytest.fixture(scope="module")
def fixture_bundle() -> CatalogBundle:
    return load_catalogs(FIXTURE_ROOT)


def _fixture_documents() -> dict[str, dict[str, Any]]:
    directory = FIXTURE_ROOT / "catalogs"
    return {name: load_yaml_mapping(directory / f"{name}.yaml") for name in CATALOG_NAMES}


def _write_catalogs(root: Path, documents: dict[str, dict[str, Any]]) -> None:
    directory = root / "catalogs"
    directory.mkdir(parents=True, exist_ok=True)
    for name, document in documents.items():
        (directory / f"{name}.yaml").write_text(
            yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )


def _expect_catalog_error(documents: dict[str, dict[str, Any]], tmp_path: Path) -> None:
    _write_catalogs(tmp_path, documents)
    with pytest.raises(CatalogLoadError):
        load_catalogs(tmp_path)


# ---------------------------------------------------------------------------
# Initial project catalogs
# ---------------------------------------------------------------------------
class TestInitialCatalogs:
    def test_initial_catalogs_are_versioned_and_empty(self) -> None:
        bundle = load_catalogs(PROJECT_ROOT)
        for catalog in (bundle.models, bundle.hardware, bundle.pricing):
            assert catalog.schema_version == "1.0.0"
            assert catalog.catalog_version == "1.0.0"
            assert catalog.items == []
            assert catalog.source_versions.root
            assert catalog.assumptions
            assert catalog.confidence is Confidence.LOW
            assert catalog.created_at.tzinfo is not None
        assert load_catalogs() == bundle

    def test_catalogs_loaded_individually_match_bundle(self) -> None:
        bundle = load_catalogs(PROJECT_ROOT)
        assert load_models_catalog(PROJECT_ROOT) == bundle.models
        assert load_hardware_catalog(PROJECT_ROOT) == bundle.hardware
        assert load_pricing_catalog(PROJECT_ROOT) == bundle.pricing

    def test_default_root_is_project_root_not_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert load_catalogs() == load_catalogs(PROJECT_ROOT)
        assert build_catalog_snapshot() == build_catalog_snapshot(PROJECT_ROOT)

    def test_initial_catalogs_contain_no_unsourced_entries(self) -> None:
        bundle = load_catalogs(PROJECT_ROOT)
        # No model/hardware/price row may exist without a real source; the
        # initial release therefore ships zero items rather than placeholders.
        assert bundle.models.items == []
        assert bundle.hardware.items == []
        assert bundle.pricing.items == []

    def test_catalog_bundle_serialization_roundtrip(self) -> None:
        bundle = load_catalogs(PROJECT_ROOT)
        assert CatalogBundle.model_validate_json(bundle.model_dump_json()) == bundle
        assert CatalogBundle.model_validate(bundle.model_dump(mode="json")) == bundle


# ---------------------------------------------------------------------------
# Fixture catalogs: explicit unknown semantics
# ---------------------------------------------------------------------------
class TestFixtureCatalogs:
    def test_fixture_catalogs_load_with_unknown_items(
        self, fixture_bundle: CatalogBundle
    ) -> None:
        models = fixture_bundle.models
        hardware = fixture_bundle.hardware
        pricing = fixture_bundle.pricing

        assert models.catalog_version == "0.9.0"
        assert hardware.catalog_version == "0.8.0"
        assert pricing.catalog_version == "0.7.0"

        model = models.items[0]
        assert model.id == "fixture-embedding-model"
        assert model.vector_dimension.status is ValueStatus.KNOWN
        assert model.vector_dimension.value == 768
        assert model.max_input_tokens.status is ValueStatus.UNKNOWN
        assert model.max_input_tokens.value is None
        assert model.local_deployment.min_memory_gb.status is ValueStatus.UNKNOWN
        assert model.local_deployment.min_memory_gb.value is None
        assert model.local_deployment.min_gpu_memory_gb.value is None
        assert model.local_deployment.min_storage_gb.value is None
        assert model.benchmark_results[0].score.status is ValueStatus.UNKNOWN
        assert model.benchmark_results[0].score.value is None
        assert model.benchmark_results[0].source_url == "unknown"

        hw = hardware.items[0]
        assert hw.id == "fixture-gpu-server"
        assert hw.specs.cpu_cores.status is ValueStatus.UNKNOWN
        assert hw.specs.memory_gb.value is None
        assert hw.specs.gpu_memory_gb.value is None
        assert hw.specs.power_watts.value is None
        assert hw.specs.storage_tb.value is None

    def test_unknown_price_stays_null_not_zero(
        self, fixture_bundle: CatalogBundle
    ) -> None:
        pricing = fixture_bundle.pricing
        unknown_item = pricing.items[0]
        known_item = pricing.items[1]
        assert unknown_item.id == "fixture-api-usage-unknown"
        assert unknown_item.price.status is ValueStatus.UNKNOWN
        assert unknown_item.price.lower is None
        assert unknown_item.price.upper is None
        payload = unknown_item.model_dump(mode="json")
        assert payload["price"] == {"status": "unknown", "lower": None, "upper": None}
        assert payload["currency"] == "USD"
        assert payload["price_unit"] == "per_1m_tokens"

        assert known_item.id == "fixture-license-package"
        assert known_item.price.status is ValueStatus.KNOWN
        assert known_item.price.lower == 1.5
        assert known_item.price.upper == 2.5

    def test_fixture_catalog_serialization_roundtrip(
        self, fixture_bundle: CatalogBundle
    ) -> None:
        assert CatalogBundle.model_validate_json(fixture_bundle.model_dump_json()) == (
            fixture_bundle
        )

    def test_fixture_catalog_reload_through_loader_after_serialization(
        self, fixture_bundle: CatalogBundle, tmp_path: Path
    ) -> None:
        documents = {
            "models": fixture_bundle.models.model_dump(mode="json"),
            "hardware": fixture_bundle.hardware.model_dump(mode="json"),
            "pricing": fixture_bundle.pricing.model_dump(mode="json"),
        }
        _write_catalogs(tmp_path, documents)
        assert load_catalogs(tmp_path) == fixture_bundle

    def test_fixture_unknown_items_are_explicitly_marked_synthetic(self) -> None:
        documents = _fixture_documents()
        for name in CATALOG_NAMES:
            assert documents[name]["confidence"] == "low"
            assert documents[name]["items"], name
            for item in documents[name]["items"]:
                assert item["source_url"] == "unknown"
                assert any(
                    ("fixture" in note.lower()) or ("夹具" in note) or ("合成" in note)
                    for note in item["notes"]
                ), item["id"]


# ---------------------------------------------------------------------------
# Snapshot determinism, committed file and round-trips
# ---------------------------------------------------------------------------
class TestCatalogSnapshot:
    def test_committed_snapshot_matches_rebuilt_snapshot(
        self, committed_snapshot: CatalogSnapshot
    ) -> None:
        rebuilt = build_catalog_snapshot(PROJECT_ROOT)
        assert rebuilt == committed_snapshot
        assert snapshot_to_json(rebuilt) == snapshot_to_json(committed_snapshot)
        text = snapshot_path(PROJECT_ROOT).read_text(encoding="utf-8")
        assert text == snapshot_to_json(rebuilt)
        raw = snapshot_path(PROJECT_ROOT).read_bytes()
        assert raw == snapshot_to_json(rebuilt).encode("utf-8")
        assert raw.endswith(b"\n")
        assert b"\r\n" not in raw

    def test_committed_snapshot_metadata(
        self, committed_snapshot: CatalogSnapshot
    ) -> None:
        snapshot = committed_snapshot
        assert snapshot.snapshot_id == "catalog-snapshot-initial"
        assert snapshot.schema_version == "1.0.0"
        assert snapshot.created_at.year == 2026
        assert snapshot.digest_algorithm == "sha256_canonical_json"
        assert snapshot.trace_id == "catalog-snapshot-initial"
        assert snapshot.assumptions
        assert snapshot.confidence is Confidence.LOW
        assert snapshot.content_digest == compute_content_digest(snapshot.catalogs)
        assert snapshot.content_digest.startswith("sha256:")
        assert len(snapshot.content_digest) == len("sha256:") + 64
        versions = snapshot.source_versions.root
        assert versions["catalog_snapshot_schema"] == "1.0.0"
        assert versions["models_catalog"] == "1.0.0"
        assert versions["hardware_catalog"] == "1.0.0"
        assert versions["pricing_catalog"] == "1.0.0"
        assert snapshot.catalogs == load_catalogs(PROJECT_ROOT)

    def test_repeated_builds_are_deterministic(self) -> None:
        renders = [snapshot_to_json(build_catalog_snapshot()) for _ in range(3)]
        assert len(set(renders)) == 1
        assert snapshot_to_json(build_catalog_snapshot()) == snapshot_path(
            PROJECT_ROOT
        ).read_text(encoding="utf-8")

    def test_snapshot_build_uses_explicit_envelope_values(self) -> None:
        snapshot = build_catalog_snapshot(
            PROJECT_ROOT,
            snapshot_id="snapshot-custom",
            created_at="2026-01-01T00:00:00Z",
            trace_id="trace-custom",
            assumptions=["custom assumption"],
            confidence=Confidence.MEDIUM,
        )
        assert snapshot.snapshot_id == "snapshot-custom"
        assert snapshot.trace_id == "trace-custom"
        assert snapshot.created_at.isoformat() == "2026-01-01T00:00:00+00:00"
        assert snapshot.assumptions == ["custom assumption"]
        assert snapshot.confidence is Confidence.MEDIUM
        assert snapshot.content_digest == compute_content_digest(snapshot.catalogs)

    def test_snapshot_build_does_not_depend_on_filesystem_location(
        self, tmp_path: Path
    ) -> None:
        documents = {
            name: load_yaml_mapping(PROJECT_ROOT / "catalogs" / f"{name}.yaml")
            for name in CATALOG_NAMES
        }
        _write_catalogs(tmp_path, documents)
        assert build_catalog_snapshot(tmp_path) == build_catalog_snapshot(PROJECT_ROOT)

    def test_snapshot_json_roundtrip_is_byte_identical(
        self, committed_snapshot: CatalogSnapshot
    ) -> None:
        text = snapshot_to_json(committed_snapshot)
        parsed = load_catalog_snapshot_json(text)
        assert parsed == committed_snapshot
        assert snapshot_to_json(parsed) == text
        assert snapshot_from_json(text) == committed_snapshot

    def test_snapshot_roundtrip_through_explicit_file(
        self, committed_snapshot: CatalogSnapshot, tmp_path: Path
    ) -> None:
        target = tmp_path / "nested" / "snapshot.json"
        write_catalog_snapshot(path=target)
        assert target.read_bytes() == snapshot_path(PROJECT_ROOT).read_bytes()
        assert load_catalog_snapshot(path=target) == committed_snapshot
        assert load_catalog_snapshot(PROJECT_ROOT) == committed_snapshot
        assert load_catalog_snapshot() == committed_snapshot

    def test_snapshot_digest_is_stable_across_processes(self) -> None:
        # The digest is derived from canonical JSON of catalogs only.
        bundle = load_catalogs(PROJECT_ROOT)
        first = compute_content_digest(bundle)
        second = compute_content_digest(CatalogBundle.model_validate_json(bundle.model_dump_json()))
        assert first == second
        assert compute_content_digest(bundle) == build_catalog_snapshot().content_digest

    def test_tampering_with_catalog_content_breaks_digest(
        self, fixture_bundle: CatalogBundle
    ) -> None:
        snapshot = CatalogSnapshot.build(
            catalogs=fixture_bundle,
            snapshot_id="fixture-snapshot",
            created_at="2026-01-01T00:00:00Z",
            trace_id="fixture-snapshot",
        )
        payload = snapshot.model_dump(mode="json")
        tampered = copy.deepcopy(payload)
        tampered["catalogs"]["pricing"]["items"][1]["price"]["upper"] = 9.5
        with pytest.raises(ValidationError):
            CatalogSnapshot.model_validate(tampered)

        wrong_digest = copy.deepcopy(payload)
        wrong_digest["content_digest"] = "sha256:" + "0" * 64
        with pytest.raises(ValidationError):
            CatalogSnapshot.model_validate(wrong_digest)

        bad_json = json.dumps(tampered, ensure_ascii=False)
        with pytest.raises(CatalogLoadError):
            load_catalog_snapshot_json(bad_json)

    def test_tampering_with_source_versions_or_schema_is_rejected(
        self, committed_snapshot: CatalogSnapshot
    ) -> None:
        payload = committed_snapshot.model_dump(mode="json")
        wrong_version = copy.deepcopy(payload)
        wrong_version["source_versions"]["models_catalog"] = "9.9.9"
        with pytest.raises(ValidationError):
            CatalogSnapshot.model_validate(wrong_version)

        wrong_schema = copy.deepcopy(payload)
        wrong_schema["schema_version"] = "2.0.0"
        with pytest.raises(ValidationError):
            CatalogSnapshot.model_validate(wrong_schema)

        wrong_algorithm = copy.deepcopy(payload)
        wrong_algorithm["digest_algorithm"] = "md5"
        with pytest.raises(ValidationError):
            CatalogSnapshot.model_validate(wrong_algorithm)

    def test_snapshot_loader_rejects_duplicate_json_keys_and_bad_json(self) -> None:
        with pytest.raises(CatalogLoadError):
            load_catalog_snapshot_json('{"snapshot_id": "a", "snapshot_id": "b"}')
        with pytest.raises(CatalogLoadError):
            load_catalog_snapshot_json("{not json")

    def test_snapshot_loader_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(CatalogLoadError):
            load_catalog_snapshot(tmp_path)


# ---------------------------------------------------------------------------
# Loader negative controls
# ---------------------------------------------------------------------------
class TestCatalogLoaderNegativeControls:
    def test_duplicate_model_item_id_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["models"]["items"].append(
            copy.deepcopy(documents["models"]["items"][0])
        )
        _expect_catalog_error(documents, tmp_path)

    def test_duplicate_hardware_item_id_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["hardware"]["items"].append(
            copy.deepcopy(documents["hardware"]["items"][0])
        )
        _expect_catalog_error(documents, tmp_path)

    def test_unknown_field_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["pricing"]["items"][0]["price_per_unit"] = 3
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "other"
        documents = _fixture_documents()
        documents["models"]["unexpected_section"] = {}
        _expect_catalog_error(documents, other)

    def test_invalid_enum_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["models"]["items"][0]["model_type"] = "invented_model_type"
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "hardware"
        documents = _fixture_documents()
        documents["hardware"]["items"][0]["hardware_type"] = "quantum_washer"
        _expect_catalog_error(documents, other)

    def test_negative_price_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["pricing"]["items"][1]["price"]["lower"] = -1
        _expect_catalog_error(documents, tmp_path)

    def test_inverted_price_range_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["pricing"]["items"][1]["price"]["lower"] = 5
        documents["pricing"]["items"][1]["price"]["upper"] = 2
        _expect_catalog_error(documents, tmp_path)

    def test_unknown_price_with_numeric_bounds_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["pricing"]["items"][0]["price"]["lower"] = 0
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "lower_only"
        documents = _fixture_documents()
        documents["pricing"]["items"][0]["price"]["upper"] = 0
        _expect_catalog_error(documents, other)

    def test_known_price_without_currency_or_unit_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["pricing"]["items"][1]["currency"] = "unknown"
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "unit"
        documents = _fixture_documents()
        documents["pricing"]["items"][1]["price_unit"] = "unknown"
        _expect_catalog_error(documents, other)

    def test_unknown_numeric_fields_with_zero_value_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["models"]["items"][0]["max_input_tokens"] = {
            "status": "unknown",
            "value": 0,
        }
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "known_null"
        documents = _fixture_documents()
        documents["models"]["items"][0]["vector_dimension"] = {
            "status": "known",
            "value": None,
        }
        _expect_catalog_error(documents, other)

        third = tmp_path / "raw_number"
        documents = _fixture_documents()
        documents["hardware"]["items"][0]["specs"]["memory_gb"] = 128
        _expect_catalog_error(documents, third)

    def test_invalid_catalog_and_item_versions_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["models"]["catalog_version"] = "1.0"
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "item"
        documents = _fixture_documents()
        documents["pricing"]["items"][0]["version"] = "v1"
        _expect_catalog_error(documents, other)

        third = tmp_path / "schema"
        documents = _fixture_documents()
        documents["pricing"]["schema_version"] = "2.0.0"
        _expect_catalog_error(documents, third)

    def test_invalid_effective_date_and_source_url_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents["models"]["items"][0]["effective_date"] = "2026-13-40"
        _expect_catalog_error(documents, tmp_path)

        other = tmp_path / "url"
        documents = _fixture_documents()
        documents["models"]["items"][0]["source_url"] = "ftp://example.invalid/x"
        _expect_catalog_error(documents, other)

    def test_duplicate_yaml_key_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        _write_catalogs(tmp_path, documents)
        target = tmp_path / "catalogs" / "models.yaml"
        target.write_text('schema_version: "1.0.0"\nschema_version: "1.0.0"\n', encoding="utf-8")
        with pytest.raises(CatalogLoadError):
            load_catalogs(tmp_path)

    def test_missing_catalog_file_rejected(self, tmp_path: Path) -> None:
        documents = _fixture_documents()
        documents.pop("pricing")
        _write_catalogs(tmp_path, documents)
        with pytest.raises(CatalogLoadError):
            load_catalogs(tmp_path)
        with pytest.raises(CatalogLoadError):
            load_pricing_catalog(tmp_path)

    def test_non_mapping_yaml_rejected(self, tmp_path: Path) -> None:
        target = tmp_path / "list.yaml"
        target.write_text("- a\n- b\n", encoding="utf-8")
        with pytest.raises(CatalogLoadError):
            load_yaml_mapping(target)
