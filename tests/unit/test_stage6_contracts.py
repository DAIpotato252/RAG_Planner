"""Stage-6 contract tests: additive schemas, weights, snapshots, export, recompute."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.catalogs import PricingCatalog
from app.schemas.costing import (
    CostSnapshot,
    CostSnapshotContent,
    build_cost_snapshot,
    cost_snapshot_content_digest,
    default_formula_registry,
    export_cost_snapshot_schema,
    export_formula_registry_schema,
)
from app.schemas.recommendation import CostEstimate, Recommendation
from app.schemas.recommendation_trace import RecommendationTrace
from app.schemas.report import Report
from app.schemas.report_export import (
    RecomputeComparison,
    ReportExportManifest,
    export_recompute_schema,
    export_report_export_schema,
)
from app.schemas.scoring import (
    RANK_WEIGHTS,
    UNKNOWN_PREFERENCE_WEIGHTS,
    SoftScoreDimension,
    SoftScoreProfile,
    export_scoring_schema,
    preference_weights,
)
from app.services.catalog_loader import (
    load_catalogs,
    load_hardware_catalog,
    load_pricing_catalog,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACTS_DIR = REPO_ROOT / "contracts"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "stage6" / "test_only_catalogs"
CNY = {"code": "CNY"}


def _known(currency=CNY, lower=10.0, upper=20.0):
    return {
        "value_status": "known",
        "lower": lower,
        "upper": upper,
        "unit": "major",
        "currency": currency,
    }


def _unknown(currency=CNY):
    return {"value_status": "unknown", "unit": "major", "currency": currency}


def _cost_payload(**overrides):
    payload = {
        "status": "estimated",
        "currency": CNY,
        "one_time": {"period": "one_time", "amount": _unknown()},
        "monthly": {"period": "monthly", "amount": _known()},
        "price_snapshot_id": "price-snap-1",
        "formula_id": "cost_estimate",
        "formula_version": "1.0.0",
        "region": "test-only",
        "tax_basis": "unknown",
        "includes_operations": True,
        "includes_monitoring": True,
        "includes_manual_review": False,
        "included_categories": ["generation_inference"],
        "excluded_categories": ["manual_review"],
        "confidence": "low",
        "assumptions": ["TEST-ONLY fixture"],
        "notes": [],
    }
    payload.update(overrides)
    return payload


def _dimensions(score=0.8, weight_by_rank=(0.4, 0.3, 0.2, 0.1)):
    names = ("quality", "cost", "latency", "ops_simplicity")
    return [
        {
            "dimension": name,
            "value_status": "known",
            "score": score,
            "weight": weight_by_rank[index],
            "basis": "TEST-ONLY synthetic basis",
            "sources": ["TEST-ONLY synthetic source"],
            "confidence": "low",
        }
        for index, name in enumerate(names)
    ]


class TestCostEstimateExtension:
    def test_legacy_17_fields_and_no_total(self):
        assert "total" not in CostEstimate.model_fields
        assert "total_cost" not in CostEstimate.model_fields
        payload = _cost_payload()
        estimate = CostEstimate.model_validate(payload)
        # Existing fields keep working without any stage-6 field supplied.
        assert estimate.status.value == "estimated"
        assert estimate.one_time.amount.value_status.value == "unknown"
        assert estimate.cost_items is None and estimate.annual is None
        rec_schema = Recommendation.model_json_schema()
        props = rec_schema["$defs"]["CostEstimate"]["properties"]
        assert "total" not in props and "total_cost" not in props
        for legacy in (
            "status",
            "currency",
            "one_time",
            "monthly",
            "price_snapshot_id",
            "formula_id",
            "formula_version",
            "region",
            "tax_basis",
            "includes_operations",
            "includes_monitoring",
            "includes_manual_review",
            "included_categories",
            "excluded_categories",
            "confidence",
            "assumptions",
            "notes",
        ):
            assert legacy in props

    def test_unknown_extended_amounts_cannot_be_known(self):
        payload = _cost_payload(
            status="unknown",
            one_time={"period": "one_time", "amount": _unknown()},
            monthly={"period": "monthly", "amount": _unknown()},
            annual=_known(),
        )
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(payload)
        ok = _cost_payload(
            status="unknown",
            one_time={"period": "one_time", "amount": _unknown()},
            monthly={"period": "monthly", "amount": _unknown()},
            annual=_unknown(),
        )
        assert CostEstimate.model_validate(ok).annual.value_status.value == "unknown"

    def test_cost_items_currency_and_identity(self):
        item = {
            "item_id": "item-1",
            "category": "generation_inference",
            "label": "TEST-ONLY token price",
            "amount": _known(),
            "basis": "TEST-ONLY synthetic",
            "confidence": "low",
        }
        estimate = CostEstimate.model_validate(
            _cost_payload(cost_items=[item], annual=_known(), tax_inclusion="unknown")
        )
        assert estimate.cost_items[0].item_id == "item-1"
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(_cost_payload(cost_items=[item, item]))
        bad_currency = dict(item, amount=_known(currency={"code": "USD"}))
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(_cost_payload(cost_items=[bad_currency]))

    def test_unit_task_requires_known_denominator(self):
        basis_known = {
            "definition": "per successful task",
            "successful_tasks_per_month": {
                "value_status": "known",
                "value": 100,
                "unit": "successful_tasks_per_month",
            },
        }
        estimate = CostEstimate.model_validate(
            _cost_payload(unit_task=_known(), unit_task_basis=basis_known)
        )
        assert estimate.unit_task is not None
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(_cost_payload(unit_task=_known()))
        basis_unknown = {
            "definition": "per successful task",
            "successful_tasks_per_month": {
                "value_status": "unknown",
                "value": None,
                "unit": "successful_tasks_per_month",
            },
        }
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(
                _cost_payload(unit_task=_known(), unit_task_basis=basis_unknown)
            )
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(
                _cost_payload(
                    unit_task=_unknown(),
                    unit_task_basis={
                        "definition": "per successful task",
                        "successful_tasks_per_month": {
                            "value_status": "known",
                            "value": 0,
                            "unit": "successful_tasks_per_month",
                        },
                    },
                )
            )

    def test_exchange_rate_unknown_not_zero(self):
        payload = _cost_payload(
            exchange_rate={
                "exchange_rate_id": "rate-1",
                "base_currency": {"code": "USD"},
                "quote_currency": {"code": "CNY"},
                "rate": {"value_status": "unknown", "rate": None},
            }
        )
        assert CostEstimate.model_validate(payload).exchange_rate.rate.rate is None
        with pytest.raises(ValidationError):
            CostEstimate.model_validate(
                _cost_payload(
                    exchange_rate={
                        "exchange_rate_id": "rate-1",
                        "base_currency": {"code": "USD"},
                        "quote_currency": {"code": "CNY"},
                        "rate": {"value_status": "known", "rate": 0},
                    }
                )
            )


class TestSoftScoring:
    def test_full_ranking_weights(self):
        order = ["quality", "cost", "latency", "ops_simplicity"]
        weights = preference_weights(order, "known")
        assert [weights[name] for name in order] == [0.4, 0.3, 0.2, 0.1]
        assert RANK_WEIGHTS == (0.4, 0.3, 0.2, 0.1)
        assert UNKNOWN_PREFERENCE_WEIGHTS == {
            "quality": 0.25,
            "cost": 0.25,
            "latency": 0.25,
            "ops_simplicity": 0.25,
        }

    def test_unknown_preference_weights(self):
        weights = preference_weights(None, "unknown")
        assert set(weights.values()) == {0.25}
        with pytest.raises(ValueError):
            preference_weights(None, "known")
        with pytest.raises(ValueError):
            preference_weights(["cost", "quality"], "known")

    def test_profile_full_ranking_and_unknown(self):
        order = ["quality", "cost", "latency", "ops_simplicity"]
        profile = SoftScoreProfile.model_validate(
            {
                "subject_id": "tier-economic",
                "subject_type": "tier",
                "preference_order": order,
                "dimensions": _dimensions(),
                "weighted_score": 0.8,
                "value_status": "known",
                "confidence": "low",
            }
        )
        assert profile.weighted_score == pytest.approx(0.8)

        unknown_dims = [dict(item) for item in _dimensions()]
        for item in unknown_dims:
            item["weight"] = 0.25
        unknown_dims[0].update(value_status="unknown", score=None)
        unknown_profile = SoftScoreProfile.model_validate(
            {
                "subject_id": "tier-balanced",
                "subject_type": "tier",
                "dimensions": unknown_dims,
                "weighted_score": None,
                "value_status": "unknown",
                "confidence": "low",
            }
        )
        assert unknown_profile.weighted_score is None
        assert unknown_profile.value_status.value == "unknown"

    def test_unknown_score_never_zero_or_known(self):
        unknown_dims = [dict(item) for item in _dimensions()]
        unknown_dims[1].update(value_status="unknown", score=None)
        with pytest.raises(ValidationError):
            SoftScoreProfile.model_validate(
                {
                    "subject_id": "tier-balanced",
                    "subject_type": "tier",
                    "preference_order": [
                        "quality",
                        "cost",
                        "latency",
                        "ops_simplicity",
                    ],
                    "dimensions": unknown_dims,
                    "weighted_score": 0.8,
                    "value_status": "known",
                    "confidence": "low",
                }
            )
        # Unknown aggregate may not carry a zero (or any) weighted score.
        with pytest.raises(ValidationError):
            SoftScoreProfile.model_validate(
                {
                    "subject_id": "tier-balanced",
                    "subject_type": "tier",
                    "dimensions": [
                        dict(item, weight=0.25) for item in unknown_dims
                    ],
                    "weighted_score": 0.0,
                    "value_status": "unknown",
                    "confidence": "low",
                }
            )
        # All dimensions known but aggregate marked unknown / missing score fails.
        known_dims = _dimensions()
        with pytest.raises(ValidationError):
            SoftScoreProfile.model_validate(
                {
                    "subject_id": "tier-balanced",
                    "subject_type": "tier",
                    "preference_order": [
                        "quality",
                        "cost",
                        "latency",
                        "ops_simplicity",
                    ],
                    "dimensions": known_dims,
                    "weighted_score": None,
                    "value_status": "known",
                    "confidence": "low",
                }
            )

    def test_weights_must_match_scheme(self):
        dims = _dimensions()
        dims[0]["weight"] = 0.5
        with pytest.raises(ValidationError):
            SoftScoreProfile.model_validate(
                {
                    "subject_id": "tier-economic",
                    "subject_type": "tier",
                    "preference_order": [
                        "cost",
                        "quality",
                        "latency",
                        "ops_simplicity",
                    ],
                    "dimensions": dims,
                    "weighted_score": None,
                    "value_status": "known",
                    "confidence": "low",
                }
            )

    def test_known_score_requires_source(self):
        with pytest.raises(ValidationError):
            SoftScoreDimension.model_validate(
                {
                    "dimension": "quality",
                    "value_status": "known",
                    "score": 0.5,
                    "weight": 0.25,
                    "basis": "TEST-ONLY",
                    "sources": [],
                    "confidence": "low",
                }
            )

    def test_scoring_schema_export(self):
        schema = export_scoring_schema()
        assert schema["$id"] == "https://rag-planner.local/contracts/scoring.schema.json"
        assert schema["x-weight-scheme"]["full_ranking_weights"][0] == {
            "rank": 1,
            "weight": 0.4,
        }
        props = schema["properties"]
        for field in (
            "score",
            "weight",
            "basis",
            "assumptions",
            "sources",
            "confidence",
            "value_status",
        ):
            assert field in schema["$defs"]["SoftScoreDimension"]["properties"]
        assert "dimensions" in props

    def test_optional_soft_scores_on_recommendation_trace_report(self):
        assert "soft_scores" in Recommendation.model_fields
        assert "soft_scores" in RecommendationTrace.model_fields
        assert "soft_scores" in Report.model_fields
        for model in (Recommendation, RecommendationTrace, Report):
            field = model.model_fields["soft_scores"]
            assert not field.is_required()


class TestSnapshotAndFormulas:
    def _pricing(self):
        return load_pricing_catalog(FIXTURE_ROOT)

    def _hardware(self):
        return load_hardware_catalog(FIXTURE_ROOT)

    def test_fixture_catalogs_load_and_are_isolated(self):
        pricing = self._pricing()
        hardware = self._hardware()
        assert pricing.catalog_version == "9.9.9-test"
        assert pricing.source_versions.root.get("stage6_fixture") == "test-only"
        assert all("test-only" in item.source_url for item in pricing.items)
        assert all("test-only" in item.source_url for item in hardware.items)
        unknown_item = next(
            item for item in pricing.items if item.id == "stage6-test-unknown-price"
        )
        assert unknown_item.price.status.value == "unknown"
        assert unknown_item.price.lower is None and unknown_item.price.upper is None
        unknown_hardware = next(
            item for item in hardware.items if item.id == "stage6-test-server-unknown"
        )
        assert unknown_hardware.specs.power_watts.value is None
        bundle = load_catalogs(FIXTURE_ROOT)
        assert bundle.models.items == []

        # Formal production catalogs stay empty (no fabricated prices).
        production_pricing = cast_pricing(REPO_ROOT)
        assert production_pricing.items == []

    def test_snapshot_digest_and_immutability(self):
        content = CostSnapshotContent(
            catalog_snapshot_id="catalog-snap-1",
            catalog_content_digest="sha256:" + "0" * 64,
            pricing_catalog_version="9.9.9-test",
            hardware_catalog_version="9.9.9-test",
            pricing_items=tuple(self._pricing().items),
            hardware_items=tuple(self._hardware().items),
        )
        snapshot = build_cost_snapshot(
            content,
            snapshot_id="cost-snap-1",
            created_at="2026-12-16T00:00:00Z",
            source_versions={"stage6_fixture": "test-only"},
            confidence="low",
            origin="test_only",
        )
        assert snapshot.content_digest == cost_snapshot_content_digest(content)
        with pytest.raises(ValidationError):
            CostSnapshot.model_validate(
                snapshot.model_dump(mode="json") | {"content_digest": "sha256:" + "1" * 64}
            )
        with pytest.raises(ValidationError):
            snapshot.created_at = "2027-01-01T00:00:00Z"  # type: ignore[misc]

    def test_production_snapshot_rejects_test_only_quotes(self):
        content = CostSnapshotContent(
            catalog_snapshot_id="catalog-snap-1",
            pricing_items=tuple(self._pricing().items),
        )
        with pytest.raises(ValidationError):
            build_cost_snapshot(
                content,
                snapshot_id="cost-snap-1",
                created_at="2026-12-16T00:00:00Z",
                source_versions={"stage6_fixture": "test-only"},
                confidence="low",
            )

    def test_snapshot_schema_export(self):
        schema = export_cost_snapshot_schema()
        assert schema["$id"] == "https://rag-planner.local/contracts/cost_snapshot.schema.json"
        assert schema["x-test-only-source-marker"] == "test-only"

    def test_formula_registry(self):
        registry = default_formula_registry()
        ids = {item.formula_id for item in registry.formulas}
        assert {
            "preference_weighted_score",
            "hardware_depreciation",
            "energy_cost",
            "currency_conversion",
            "annual_cost_aggregation",
            "unit_task_cost",
        } <= ids
        formula = registry.get("unit_task_cost", "1.0.0")
        assert formula.deterministic is True
        assert "unknown" in formula.unknown_policy.lower()
        schema = export_formula_registry_schema()
        assert schema["$id"] == (
            "https://rag-planner.local/contracts/formula_registry.schema.json"
        )
        with pytest.raises(ValidationError):
            type(registry).model_validate(
                registry.model_dump(mode="json")
                | {"formulas": [formula.model_dump(mode="json")] * 2}
            )


def cast_pricing(root: Path) -> PricingCatalog:
    bundle = load_catalogs(root)
    return bundle.pricing


class TestExportAndRecompute:
    def test_manifest_rules(self):
        manifest = ReportExportManifest.model_validate(
            {
                "export_id": "export-1",
                "report_id": "report-1",
                "recommendation_id": "rec-1",
                "trace_id": "trace-1",
                "report_schema_version": "1.0.0",
                "format": "json",
                "media_type": "application/json; charset=utf-8",
                "filename": "report-1.json",
                "created_at": "2026-12-16T00:00:00Z",
                "report_digest": "sha256:" + "a" * 64,
                "artifact_digest": "sha256:" + "b" * 64,
                "byte_size": 123,
                "source_versions": {"stage6": "1.0.0"},
            }
        )
        assert manifest.format.value == "json"
        with pytest.raises(ValidationError):
            ReportExportManifest.model_validate(
                manifest.model_dump(mode="json")
                | {"format": "html", "media_type": "text/html; charset=utf-8"}
            )
        with pytest.raises(ValidationError):
            ReportExportManifest.model_validate(
                manifest.model_dump(mode="json") | {"filename": "../report.json"}
            )
        schema = export_report_export_schema()
        assert schema["$id"] == (
            "https://rag-planner.local/contracts/report_export.schema.json"
        )

    def test_recompute_comparison_invariants(self):
        base = {
            "status": "matched",
            "report_id": "report-1",
            "recommendation_id": "rec-1",
            "trace_id": "trace-1",
            "report_digest": "sha256:" + "a" * 64,
            "recomputed_digest": "sha256:" + "a" * 64,
            "compared_field_count": 1,
        }
        comparison = RecomputeComparison.model_validate(base)
        assert comparison.differences == ()
        with pytest.raises(ValidationError):
            RecomputeComparison.model_validate(base | {"status": "mismatched"})
        with pytest.raises(ValidationError):
            RecomputeComparison.model_validate(
                base
                | {
                    "differences": [
                        {
                            "path": "tiers[0].cost.monthly",
                            "expected": 10,
                            "actual": 12,
                            "kind": "value_mismatch",
                        }
                    ]
                }
            )
        mismatched = RecomputeComparison.model_validate(
            base
            | {
                "status": "mismatched",
                "differences": [
                    {
                        "path": "tiers[0].cost.monthly",
                        "expected": 10,
                        "actual": 12,
                        "kind": "value_mismatch",
                    }
                ],
            }
        )
        assert mismatched.status == "mismatched"
        schema = export_recompute_schema()
        assert schema["$id"] == "https://rag-planner.local/contracts/recompute.schema.json"

    def test_checked_in_schema_files_exist(self):
        for name in (
            "scoring",
            "cost_snapshot",
            "formula_registry",
            "report_export",
            "recompute",
        ):
            path = CONTRACTS_DIR / f"{name}.schema.json"
            assert path.exists(), path
            loaded = json.loads(path.read_text(encoding="utf-8"))
            assert loaded["$id"] == f"https://rag-planner.local/contracts/{name}.schema.json"
