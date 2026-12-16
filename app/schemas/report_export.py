"""Phase 6 report export manifest and recompute comparison contracts.

Export conventions
------------------
* A JSON export is the canonical :class:`~app.schemas.report.Report` JSON
  itself and validates against ``report.schema.json``.
* An HTML export is a single HTML document that embeds the report data and
  renders it with escaped user text; it is described by a
  :class:`ReportExportManifest`.
* For both formats the manifest is a *sidecar* metadata record (it never lives
  inside the file it describes), so ``artifact_digest`` can cover the exact
  exported bytes without a self-reference.

Traceability
------------
``report_digest`` is the canonical JSON SHA-256 of the report object;
``artifact_digest`` is the SHA-256 of the exact exported file bytes and
``byte_size`` its size.  Formula/scoring/cost-snapshot references pin the
versions used so the report can be recomputed and compared.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, model_validator

from app.schemas.common import (
    ArtifactId,
    Digest,
    FormulaReference,
    JsonValue,
    SourceVersions,
    StrictBool,
    StrictInt,
    StrictModel,
    TraceId,
    UtcDatetime,
    VersionString,
    ensure_unique,
    non_blank_text,
)
from app.schemas.report import REPORT_SCHEMA_ID
from app.schemas.benchmark_provenance import MetricSource

__all__ = [
    "ExportFormat",
    "RECOMPUTE_SCHEMA_ID",
    "RECOMPUTE_SCHEMA_VERSION",
    "REPORT_EXPORT_SCHEMA_ID",
    "REPORT_EXPORT_SCHEMA_VERSION",
    "RecomputeCalibrationSource",
    "RecomputeComparison",
    "RecomputeDifference",
    "RecomputeIgnoredField",
    "ReportExportManifest",
    "export_recompute_schema",
    "export_report_export_schema",
]

REPORT_EXPORT_SCHEMA_ID = (
    "https://rag-planner.local/contracts/report_export.schema.json"
)
REPORT_EXPORT_SCHEMA_VERSION = "1.0.0"
RECOMPUTE_SCHEMA_ID = "https://rag-planner.local/contracts/recompute.schema.json"
RECOMPUTE_SCHEMA_VERSION = "1.0.0"

MEDIA_TYPE_BY_FORMAT: dict[str, str] = {
    "json": "application/json; charset=utf-8",
    "html": "text/html; charset=utf-8",
}
EXTENSION_BY_FORMAT: dict[str, str] = {"json": ".json", "html": ".html"}


class ExportFormat(str, Enum):
    JSON = "json"
    HTML = "html"


class ReportExportManifest(StrictModel):
    """Traceability manifest for one exported report file (JSON or HTML)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: Literal["1.0.0"] = REPORT_EXPORT_SCHEMA_VERSION
    export_id: ArtifactId
    report_id: ArtifactId
    recommendation_id: ArtifactId
    trace_id: TraceId
    report_schema_id: Literal["https://rag-planner.local/contracts/report.schema.json"] = (
        REPORT_SCHEMA_ID
    )
    report_schema_version: VersionString
    format: ExportFormat
    media_type: Literal[
        "application/json; charset=utf-8",
        "text/html; charset=utf-8",
    ]
    filename: non_blank_text(200)
    created_at: UtcDatetime
    encoding: Literal["utf-8"] = "utf-8"
    report_digest: Digest
    artifact_digest: Digest
    byte_size: Annotated[StrictInt, Field(ge=0)]
    source_versions: SourceVersions
    cost_snapshot_id: ArtifactId | None = None
    cost_snapshot_digest: Digest | None = None
    price_snapshot_id: ArtifactId | None = None
    formula_refs: tuple[FormulaReference, ...] = ()
    weight_scheme_version: VersionString | None = None
    scoring_version: VersionString | None = None
    test_only: StrictBool = False
    assumptions: tuple[non_blank_text(500), ...] = ()
    calibration_version_id: ArtifactId | None = None
    calibration_ids: tuple[ArtifactId, ...] = ()
    benchmark_run_ids: tuple[ArtifactId, ...] = ()
    benchmark_trace_ids: tuple[TraceId, ...] = ()
    calibration_snapshot_id: ArtifactId | None = None
    calibration_snapshot_digest: Digest | None = None
    affects_ranking: StrictBool | None = None

    @model_validator(mode="after")
    def _check_manifest(self) -> "ReportExportManifest":
        if not self.source_versions:
            raise ValueError("source_versions must not be empty")
        expected_media = MEDIA_TYPE_BY_FORMAT[self.format.value]
        if self.media_type != expected_media:
            raise ValueError(
                f"format={self.format.value} requires media_type={expected_media}"
            )
        extension = EXTENSION_BY_FORMAT[self.format.value]
        if not self.filename.endswith(extension):
            raise ValueError(
                f"format={self.format.value} requires a filename ending in {extension}"
            )
        if (
            "/" in self.filename
            or "\\" in self.filename
            or ".." in self.filename
            or self.filename.startswith(".")
        ):
            raise ValueError(
                "filename must be a plain basename without path separators or '..'"
            )
        if self.cost_snapshot_digest is not None and self.cost_snapshot_id is None:
            raise ValueError("cost_snapshot_digest requires cost_snapshot_id")
        ensure_unique(
            [f"{item.formula_id}@{item.formula_version}" for item in self.formula_refs]
        )
        provenance_fields_present = bool(
            self.calibration_ids
            or self.benchmark_run_ids
            or self.benchmark_trace_ids
            or self.calibration_snapshot_id is not None
            or self.calibration_snapshot_digest is not None
            or self.affects_ranking is not None
        )
        if self.calibration_version_id is None and provenance_fields_present:
            raise ValueError(
                "calibration provenance fields require calibration_version_id"
            )
        if self.calibration_snapshot_digest is not None and self.calibration_snapshot_id is None:
            raise ValueError("calibration_snapshot_digest requires calibration_snapshot_id")
        return self


class RecomputeDifference(StrictModel):
    """One difference at a JSON path between the original and recomputed report."""

    path: non_blank_text(300)
    expected: JsonValue | None = None
    actual: JsonValue | None = None
    kind: Literal[
        "value_mismatch",
        "missing_in_recomputed",
        "unexpected_in_recomputed",
    ]
    message: non_blank_text(500) | None = None


class RecomputeIgnoredField(StrictModel):
    """A volatile field deliberately excluded from comparison, with its reason."""

    path: non_blank_text(300)
    reason: non_blank_text(300)


class RecomputeCalibrationSource(StrictModel):
    """Calibration provenance snapshot pinned into a recompute comparison."""

    calibration_version_id: ArtifactId
    calibration_ids: tuple[ArtifactId, ...] = ()
    mapping_id: ArtifactId | None = None
    mapping_version: VersionString | None = None
    run_ids: tuple[ArtifactId, ...] = ()
    benchmark_trace_ids: tuple[TraceId, ...] = ()
    snapshot_id: ArtifactId
    snapshot_digest: Digest
    metric_sources: dict[str, MetricSource] = Field(default_factory=dict)
    affects_ranking: StrictBool | None = None


class RecomputeComparison(StrictModel):
    """Result of comparing an original exported report against a recomputed one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    comparison_version: Literal["1.0.0"] = RECOMPUTE_SCHEMA_VERSION
    status: Literal["matched", "mismatched"]
    report_id: ArtifactId
    recommendation_id: ArtifactId
    trace_id: TraceId
    report_digest: Digest
    recomputed_digest: Digest
    compared_field_count: Annotated[StrictInt, Field(ge=0)]
    compared_paths: tuple[non_blank_text(300), ...] = Field(default=(), max_length=2000)
    ignored_fields: tuple[RecomputeIgnoredField, ...] = ()
    differences: tuple[RecomputeDifference, ...] = ()
    formula_refs: tuple[FormulaReference, ...] = ()
    cost_snapshot_id: ArtifactId | None = None
    weight_scheme_version: VersionString | None = None
    scoring_version: VersionString | None = None
    test_only: StrictBool = False
    calibration_source: RecomputeCalibrationSource | None = None

    @model_validator(mode="after")
    def _check_status(self) -> "RecomputeComparison":
        if self.status == "matched" and self.differences:
            raise ValueError("status=matched requires no differences")
        if self.status == "mismatched" and not self.differences:
            raise ValueError("status=mismatched requires at least one difference")
        ensure_unique(
            [f"{item.formula_id}@{item.formula_version}" for item in self.formula_refs]
        )
        return self


def export_report_export_schema() -> dict[str, Any]:
    """Build the report export manifest JSON Schema (Draft 2020-12)."""
    schema = ReportExportManifest.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = REPORT_EXPORT_SCHEMA_ID
    schema["title"] = "ReportExportManifest"
    schema["description"] = (
        "Phase 6 report export manifest: traceability and digests for one JSON or "
        "HTML report file. The manifest is a sidecar record, never embedded in the "
        "described file."
    )
    schema["x-schema-version"] = REPORT_EXPORT_SCHEMA_VERSION
    schema["x-export-formats"] = {
        "json": {
            "media_type": MEDIA_TYPE_BY_FORMAT["json"],
            "extension": EXTENSION_BY_FORMAT["json"],
            "payload": "canonical Report JSON validating against report.schema.json",
        },
        "html": {
            "media_type": MEDIA_TYPE_BY_FORMAT["html"],
            "extension": EXTENSION_BY_FORMAT["html"],
            "payload": "single HTML document with escaped user text",
        },
    }
    schema["x-digests"] = {
        "report_digest": "SHA-256 of canonical JSON of the report object",
        "artifact_digest": "SHA-256 of the exact exported file bytes",
    }
    schema["x-semantics"] = {
        "sidecar": (
            "The manifest describes the exported file and is stored beside it; it "
            "is never embedded in the file, so artifact_digest has no self-reference."
        ),
        "test_only": (
            "test_only=true marks a fixture export; production exports keep false."
        ),
    }
    return schema


def export_recompute_schema() -> dict[str, Any]:
    """Build the recompute comparison JSON Schema (Draft 2020-12)."""
    schema = RecomputeComparison.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = RECOMPUTE_SCHEMA_ID
    schema["title"] = "RecomputeComparison"
    schema["description"] = (
        "Phase 6 deterministic recompute comparison: original vs recomputed report "
        "digests, compared paths, ignored volatile fields and structured differences."
    )
    schema["x-schema-version"] = RECOMPUTE_SCHEMA_VERSION
    schema["x-semantics"] = {
        "status": (
            "matched requires zero differences; mismatched requires at least one "
            "structured difference."
        ),
        "ignored_fields": (
            "Every ignored volatile field must be listed with a reason; ignored "
            "fields are excluded from comparison and documented."
        ),
        "digests": (
            "report_digest is the original report's canonical digest; "
            "recomputed_digest is the recomputed report's canonical digest."
        ),
    }
    return schema
