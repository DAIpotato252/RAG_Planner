"""Build optional Stage-7 provenance links for calibrated reports.

This module owns the one place where the stage-5 "document sample" source is
distinguished from a pure rule estimate.  The classification is deterministic
and purely name based (document/storage volume fields come from the stage-5
document analysis sample; every other estimate field is a rule/formula
estimate).  Only an applied, qualified real measurement becomes
``poc_measured``; rejected records keep their baseline source.
"""

from __future__ import annotations

from typing import Any, Mapping

from app.schemas.benchmark import (
    CalibrationRecord,
    EstimateValue,
    MetricToEstimateMapping,
)
from app.schemas.benchmark_provenance import (
    BenchmarkProvenance,
    MetricProvenanceEntry,
    MetricSource,
    RankingImpact,
)
from app.schemas.report import Report

__all__ = [
    "DOCUMENT_SAMPLE_FIELD_MARKERS",
    "build_calibration_provenance",
    "build_ranking_impact",
    "classify_estimate_source",
]

# An estimate field is attributed to the phase-5 document/load sample when its
# name refers to a document-derived quantity.  Hardware capacity, latency,
# cost and quality fields remain rule/formula estimates.
DOCUMENT_SAMPLE_FIELD_MARKERS: tuple[str, ...] = (
    "document",
    "chunk",
    "token_count",
    "text_characters",
    "text_storage",
    "vector_raw_storage",
    "vector_storage",
    "metadata_storage",
    "index_storage",
    "total_storage",
    "storage_requirement",
    "storage_bytes",
    "page_count",
    "file_count",
    "incremental_storage",
    "document_sample",
)


def classify_estimate_source(estimate_field: str) -> MetricSource:
    """Classify a baseline estimate field as document_sample or estimate."""
    lowered = str(estimate_field).lower()
    if any(marker in lowered for marker in DOCUMENT_SAMPLE_FIELD_MARKERS):
        return MetricSource.DOCUMENT_SAMPLE
    return MetricSource.ESTIMATE


def _tier_templates(report: Report) -> dict[str, str | None]:
    return {
        tier.tier.value: (
            tier.solution.architecture_template_id if tier.solution is not None else None
        )
        for tier in report.tiers
    }


def _tier_statuses(report: Report) -> dict[str, str]:
    return {tier.tier.value: tier.status.value for tier in report.tiers}


def _ranking_signature(report: Report) -> tuple[Any, ...]:
    items = []
    for profile in report.soft_scores:
        items.append(
            (
                profile.subject_type,
                profile.subject_id,
                profile.weighted_score,
                profile.value_status.value,
                profile.tie_break_key,
            )
        )
    return tuple(sorted(items, key=lambda item: (item[0], item[1])))


def build_ranking_impact(baseline_report: Report, calibrated_report: Report) -> RankingImpact:
    """Describe how calibration changed (or did not change) recommendation ranking."""
    changed_fields: list[str] = []
    if baseline_report.status is not calibrated_report.status:
        changed_fields.append("status")
    baseline_min = (
        baseline_report.minimum_viable_tier.value
        if baseline_report.minimum_viable_tier is not None
        else None
    )
    calibrated_min = (
        calibrated_report.minimum_viable_tier.value
        if calibrated_report.minimum_viable_tier is not None
        else None
    )
    if baseline_min != calibrated_min:
        changed_fields.append("minimum_viable_tier")
    baseline_templates = _tier_templates(baseline_report)
    calibrated_templates = _tier_templates(calibrated_report)
    baseline_statuses = _tier_statuses(baseline_report)
    calibrated_statuses = _tier_statuses(calibrated_report)
    for tier_name in ("economic", "balanced", "high_quality"):
        if baseline_templates.get(tier_name) != calibrated_templates.get(tier_name):
            changed_fields.append(f"tier.{tier_name}.template")
        if baseline_statuses.get(tier_name) != calibrated_statuses.get(tier_name):
            changed_fields.append(f"tier.{tier_name}.status")
    if _ranking_signature(baseline_report) != _ranking_signature(calibrated_report):
        changed_fields.append("soft_scores.ranking")
    affects_ranking = bool(changed_fields)
    if affects_ranking:
        summary = (
            "校准影响了推荐排序或分档结果：" + "、".join(changed_fields) + " 发生变化。"
        )
    else:
        summary = "校准未改变推荐排序、分档模板或分档状态；仅更新了指标值。"
    return RankingImpact(
        affects_ranking=affects_ranking,
        summary=summary,
        baseline_status=baseline_report.status.value,
        calibrated_status=calibrated_report.status.value,
        baseline_minimum_viable_tier=baseline_min,
        calibrated_minimum_viable_tier=calibrated_min,
        baseline_tier_templates=baseline_templates,
        calibrated_tier_templates=calibrated_templates,
        baseline_tier_statuses=baseline_statuses,
        calibrated_tier_statuses=calibrated_statuses,
        changed_fields=changed_fields,
    )


def build_calibration_provenance(
    *,
    calibration_version_id: str,
    mapping: MetricToEstimateMapping,
    run_id: str,
    run_trace_id: str,
    baseline_report: Report,
    baseline_estimates: Mapping[str, EstimateValue],
    calibrated_report: Report,
    records: list[CalibrationRecord],
    replacement_reasons: Mapping[str, str] | None = None,
    target_template_id: str | None = None,
) -> BenchmarkProvenance:
    """Build the provenance document attached to the calibrated report."""
    baseline_sources = {
        field_name: classify_estimate_source(field_name)
        for field_name in baseline_estimates
    }
    calibrated_sources = dict(baseline_sources)
    applied_records = [record for record in records if record.applied]
    for record in applied_records:
        calibrated_sources[record.estimate_field] = MetricSource.POC_MEASURED

    entries_by_id: dict[str, Any] = {entry.entry_id: entry for entry in mapping.entries}
    entries_by_field: dict[str, Any] = {
        entry.estimate_field: entry for entry in mapping.entries
    }
    reasons = replacement_reasons or {}
    metric_changes: list[MetricProvenanceEntry] = []
    for record in records:
        entry = entries_by_id.get(record.entry_id) or entries_by_field.get(
            record.estimate_field
        )
        baseline_source = baseline_sources.get(
            record.estimate_field, classify_estimate_source(record.estimate_field)
        )
        applied = bool(record.applied)
        metric_changes.append(
            MetricProvenanceEntry(
                entry_id=entry.entry_id if entry is not None else record.entry_id,
                estimate_field=record.estimate_field,
                benchmark_metric=(
                    entry.benchmark_metric if entry is not None else None
                ),
                aggregate_statistic=(
                    entry.aggregate_statistic if entry is not None else None
                ),
                estimate_domain=entry.estimate_domain if entry is not None else None,
                source_before=baseline_source,
                source_after=(
                    MetricSource.POC_MEASURED if applied else baseline_source
                ),
                unit=(
                    record.previous_estimate.unit
                    if record.previous_estimate.unit is not None
                    else (entry.estimate_unit if entry is not None else "unknown")
                ),
                baseline_estimate=baseline_estimates.get(record.estimate_field),
                measured=record.measured,
                calibrated_estimate=record.new_estimate if applied else None,
                applied=applied,
                rejection_reason=(
                    None
                    if applied
                    else (
                        reasons.get(record.estimate_field)
                        or (
                            record.rejection_reason.value
                            if record.rejection_reason is not None
                            else None
                        )
                    )
                ),
                calibration_id=record.calibration_id if applied else None,
                run_id=record.run_id,
                trace_id=record.trace_id,
                notes=list(record.notes),
            )
        )

    return BenchmarkProvenance(
        calibration_version_id=calibration_version_id,
        calibration_ids=[record.calibration_id for record in applied_records],
        mapping_id=mapping.mapping_id,
        mapping_version=mapping.mapping_version,
        baseline_report_id=baseline_report.id,
        baseline_recommendation_id=baseline_report.recommendation_id,
        target_template_id=target_template_id,
        run_ids=[run_id],
        benchmark_trace_ids=[run_trace_id],
        baseline_metric_sources=baseline_sources,
        calibrated_metric_sources=calibrated_sources,
        metric_changes=metric_changes,
        ranking_impact=build_ranking_impact(baseline_report, calibrated_report),
        notes=[
            "provenance links this calibrated report to its qualified benchmark run",
            "only applied qualified real measurements are marked poc_measured",
        ],
    )
