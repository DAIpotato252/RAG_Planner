"""Deterministic recomputation of a persisted report from its saved snapshots.

This module never consults the current catalog files, rule files, price files
or the wall clock.  It rebuilds the recommendation and the report from the
saved input/rule/catalog/calculation snapshots using the same Phase 6 cost and
scoring services, pins the original ``created_at`` and ``report_id``, and
compares the result field by field with the stored report.

Every volatile field excluded from the comparison (``created_at``) is listed
explicitly in ``ignored_fields`` with a reason.  Differences are never hidden:
a mismatched comparison always carries structured differences and exit status
information is the CLI's concern (see :mod:`app.cli.recompute`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from app.schemas.report import Report
from app.schemas.report_export import (
    RecomputeCalibrationSource,
    RecomputeComparison,
    RecomputeDifference,
    RecomputeIgnoredField,
)
from app.services.recommendation_engine import build_recommendation
from app.services.report_engine import build_report
from app.services.report_export import (
    is_test_only_catalog_content,
    report_digest,
)
from app.services.report_store import (
    ReportStoreError,
    load_report_context,
)

__all__ = [
    "RecomputeError",
    "IGNORED_VOLATILE_FIELDS",
    "flatten_report",
    "recompute_report",
]


class RecomputeError(RuntimeError):
    """Raised when a report cannot be deterministically recomputed."""

    code = "recompute_failed"


IGNORED_VOLATILE_FIELDS: tuple[RecomputeIgnoredField, ...] = (
    RecomputeIgnoredField(
        path="$.created_at",
        reason=(
            "报告生成时间戳；复算沿用原报告的 created_at 作为输入，不重新读取当前时钟，"
            "该字段不参与字段比较并在摘要中以钉住值参与，故不会掩盖其他差异。"
        ),
    ),
)
_IGNORED_PATHS = frozenset(item.path for item in IGNORED_VOLATILE_FIELDS)


def _leaf_paths(
    value: Any, prefix: str, out: list[tuple[str, Any]]
) -> None:
    if isinstance(value, Mapping):
        if not value:
            out.append((prefix or "$", value))
            return
        for key in sorted(value, key=str):
            child = prefix + "." + str(key) if prefix else "$." + str(key)
            _leaf_paths(value[key], child, out)
    elif isinstance(value, list):
        if not value:
            out.append((prefix or "$", value))
            return
        for index, item in enumerate(value):
            _leaf_paths(item, f"{prefix}[{index}]", out)
    else:
        out.append((prefix or "$", value))


def flatten_report(report: Report) -> dict[str, Any]:
    """Flatten the report JSON into deterministic leaf paths."""
    out: list[tuple[str, Any]] = []
    _leaf_paths(report.model_dump(mode="json"), "", out)
    return dict(sorted(out, key=lambda item: item[0]))


def _canonical(value: Any) -> str:
    import json

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _compare(
    original: Report, recomputed: Report
) -> tuple[
    int,
    tuple[str, ...],
    tuple[RecomputeDifference, ...],
]:
    original_flat = flatten_report(original)
    recomputed_flat = flatten_report(recomputed)
    paths = sorted(
        (set(original_flat) | set(recomputed_flat)) - _IGNORED_PATHS
    )
    compared = sorted((set(original_flat) & set(recomputed_flat)) - _IGNORED_PATHS)
    differences: list[RecomputeDifference] = []
    for path in paths:
        in_original = path in original_flat
        in_recomputed = path in recomputed_flat
        expected = original_flat.get(path)
        actual = recomputed_flat.get(path)
        if not in_recomputed:
            differences.append(
                RecomputeDifference(
                    path=path[:300],
                    expected=expected,
                    actual=None,
                    kind="missing_in_recomputed",
                    message="field is present in the stored report but absent from the recomputed report",
                )
            )
        elif not in_original:
            differences.append(
                RecomputeDifference(
                    path=path[:300],
                    expected=None,
                    actual=actual,
                    kind="unexpected_in_recomputed",
                    message="field is present in the recomputed report but absent from the stored report",
                )
            )
        elif _canonical(expected) != _canonical(actual):
            differences.append(
                RecomputeDifference(
                    path=path[:300],
                    expected=expected,
                    actual=actual,
                    kind="value_mismatch",
                    message="recomputed value differs from the stored report value",
                )
            )
    return len(compared), tuple(compared[:2000]), tuple(differences)


def recompute_report(
    db_path: str | Path, report_id: str
) -> RecomputeComparison:
    """Recompute ``report_id`` from persisted snapshots and compare.

    Raises :class:`app.services.report_store.ReportNotFoundError` when the
    report is absent, :class:`app.services.report_store.ReportSnapshotMissingError`
    when a snapshot row is missing, and :class:`RecomputeError` when the saved
    snapshots are invalid or rebuilding fails.
    """
    context = load_report_context(db_path, report_id)
    original: Report = context["report"]
    try:
        result = build_recommendation(
            context["profile"],
            catalog_snapshot=context["engine_catalog_snapshot"],
            workload=context["workload"],
            score_evidence=context["score_evidence"],
            provenance=context["provenance"],
        )
        recomputed = build_report(
            context["profile"],
            result,
            rule_catalogs=context["rule_catalogs"],
            architectures=context["architectures"],
            catalogs=context["catalogs"],
            engine_catalog_snapshot=context["engine_catalog_snapshot"],
            workload=context["workload"],
            score_evidence=context["score_evidence"],
            created_at=original.created_at,
            report_id=original.id,
            provenance=context["provenance"],
        )
    except ReportStoreError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed with a stable error
        raise RecomputeError(
            f"report recomputation failed: {type(exc).__name__}"
        ) from exc

    compared_count, compared_paths, differences = _compare(original, recomputed)
    status = "matched" if not differences else "mismatched"

    cost = original.cost_summary
    soft_scores = original.soft_scores
    weight_scheme_version = (
        soft_scores[0].weight_scheme_version if soft_scores else None
    )
    scoring_version = soft_scores[0].scoring_version if soft_scores else None
    cost_snapshot_id = cost.cost_snapshot_id if cost is not None else None
    calibration_source: RecomputeCalibrationSource | None = None
    provenance = original.provenance
    if provenance is not None:
        snapshot = context.get("calibration_snapshot")
        if not isinstance(snapshot, Mapping):
            raise RecomputeError("calibration snapshot is missing for a calibrated report")
        calibration_source = RecomputeCalibrationSource(
            calibration_version_id=provenance.calibration_version_id,
            calibration_ids=tuple(provenance.calibration_ids),
            mapping_id=provenance.mapping_id,
            mapping_version=provenance.mapping_version,
            run_ids=tuple(provenance.run_ids),
            benchmark_trace_ids=tuple(provenance.benchmark_trace_ids),
            snapshot_id=str(snapshot.get("snapshot_id", "")),
            snapshot_digest=str(snapshot.get("content_sha256", "")),
            metric_sources=dict(provenance.calibrated_metric_sources),
            affects_ranking=provenance.ranking_impact.affects_ranking,
        )

    return RecomputeComparison(
        status=status,
        report_id=original.id,
        recommendation_id=original.recommendation_id,
        trace_id=original.trace_id,
        report_digest=report_digest(original),
        recomputed_digest=report_digest(recomputed),
        compared_field_count=compared_count,
        compared_paths=compared_paths,
        ignored_fields=IGNORED_VOLATILE_FIELDS,
        differences=differences,
        formula_refs=tuple(original.version_stamp.formula_versions),
        cost_snapshot_id=cost_snapshot_id,
        weight_scheme_version=weight_scheme_version,
        scoring_version=scoring_version,
        test_only=is_test_only_catalog_content(original.catalog_snapshot.content),
        calibration_source=calibration_source,
    )


def comparison_to_json(comparison: RecomputeComparison) -> str:
    """Deterministic pretty JSON for CLI output."""
    import json

    return json.dumps(
        comparison.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    )
