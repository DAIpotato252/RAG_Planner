"""Persistence, freshness and orchestration for Phase 6 reports.

A report is generated from an **already saved** CompanyProfile snapshot
(keyed by its ``trace_id``).  The full deterministic recommendation (cost +
soft scoring, built from the pinned catalog snapshot) and the report are
computed together and persisted with explicit copies of six snapshots:

* ``input`` - the CompanyProfile snapshot;
* ``rule`` - the pinned rule catalogs;
* ``catalog`` - architectures, model/hardware/price catalogs, the engine
  catalog snapshot (price snapshot), workload estimates and score evidence;
* ``price`` - the price-bearing engine catalog snapshot on its own (or an
  explicit ``present: false`` marker when the report carries no price snapshot);
* ``formula`` - the formula versions and the calculation formula reference
  pinned by the report;
* ``calculation`` - the cost calculation of the minimum viable tier, with its
  formula, parameters, unit, result and price snapshot reference.

Reports are append-safe: regenerating for the same input snapshot (same
deterministic report id) is idempotent and returns the stored row; a new input
snapshot produces a new report and marks the older reports of the same input
lineage (wizard draft, or bare profile trace) as stale.  Stale reports stay
readable for traceability, but every read exposes their freshness and the
download endpoints send ``X-Report-Stale: true`` so they can never be passed
off as the latest report.

All SQL uses ``?`` bound parameters.  Stored JSON is re-validated through the
contract models on read; a corrupt row fails closed.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from app.db.connection import open_connection
from app.schemas.architectures import ArchitectureCatalog
from app.schemas.catalogs import CatalogBundle, CatalogSnapshot
from app.schemas.common import canonical_json_digest
from app.schemas.company_profile import CompanyProfile
from app.schemas.policy_rules import RuleCatalogSet
from app.schemas.report import Report
from app.schemas.workload_profile import WorkloadProfileResult
from app.services.catalog_loader import (
    build_catalog_snapshot,
    load_architectures,
    load_catalog_snapshot,
    load_rule_catalogs,
)
from app.services.recommendation_engine import build_recommendation
from app.services.recommendation_store import load_profile_for_recommendation
from app.services.report_engine import build_report
from app.services.report_export import report_canonical_json, report_digest
from app.services.scoring_engine import DimensionEvidence
from app.services.workload_profiling import profile_company_profile

__all__ = [
    "ReportNotFoundError",
    "ReportStoreError",
    "ReportSnapshotMissingError",
    "generate_and_save_report",
    "get_report",
    "get_report_record",
    "list_reports",
    "load_report_context",
    "load_report_snapshots",
    "mark_report_stale",
]

REPORT_SNAPSHOT_KINDS = ("input", "rule", "catalog", "price", "formula", "calculation")


class ReportNotFoundError(LookupError):
    """Raised when no persisted report exists for ``report_id``."""

    def __init__(self, report_id: str) -> None:
        self.report_id = report_id
        super().__init__(f"report not found for report_id={report_id!r}")


class ReportStoreError(RuntimeError):
    """Raised when stored report data cannot be trusted."""


class ReportSnapshotMissingError(ReportStoreError):
    """Raised when one or more persisted report snapshots are missing."""

    def __init__(self, report_id: str, missing_kinds: tuple[str, ...]) -> None:
        self.report_id = report_id
        self.missing_kinds = missing_kinds
        super().__init__(
            "report snapshots are missing for report_id="
            f"{report_id!r}: {', '.join(missing_kinds)}"
        )


_INSERT_REPORT_SQL = """
INSERT INTO reports (
    report_id,
    recommendation_id,
    trace_id,
    status,
    input_snapshot_id,
    input_sha256,
    input_lineage,
    draft_id,
    report_json,
    recommendation_json,
    trace_json,
    report_digest,
    created_at,
    saved_at,
    stale,
    stale_reason,
    stale_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL)
"""

_INSERT_SNAPSHOT_SQL = """
INSERT INTO report_snapshots (
    report_id,
    kind,
    snapshot_id,
    schema_version,
    content_sha256,
    snapshot_json,
    created_at
) VALUES (?, ?, ?, ?, ?, ?, ?)
"""

_SELECT_REPORT_SQL = """
SELECT rowid AS _rowid, * FROM reports WHERE report_id = ?
"""


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _canonical_json(value: Any) -> str:
    import json

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _strip_created_at(document: Mapping[str, Any]) -> dict[str, Any]:
    copied = dict(document)
    copied.pop("created_at", None)
    return copied


def _load_saved_workload(
    db_path: str | Path, trace_id: str
) -> WorkloadProfileResult | None:
    """Load the saved workload profile for a wizard snapshot.

    Returns ``None`` only when the snapshot query succeeds and no
    ``wizard_snapshots`` row exists.  Storage/read failures (``sqlite3.Error``,
    ``OSError``, ...) propagate so report generation fails explicitly instead
    of silently recomputing the workload and losing the saved snapshot.
    """
    with open_connection(db_path) as connection:
        row = connection.execute(
            "SELECT workload_profile_json FROM wizard_snapshots WHERE trace_id = ?",
            (trace_id,),
        ).fetchone()
    if row is None:
        return None
    import json

    try:
        return WorkloadProfileResult.model_validate(
            json.loads(row["workload_profile_json"])
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise ReportStoreError(
            "stored workload profile of the wizard snapshot failed validation"
        ) from exc


def _lineage_for_connection(connection: Any, trace_id: str) -> tuple[str, str | None]:
    """Resolve the input lineage for ``trace_id`` on an open connection.

    Falls back to ``trace:<trace_id>`` only when the query succeeds and no
    ``wizard_snapshots`` row exists.  Database read errors propagate so the
    caller fails closed instead of persisting a report with wrong lineage.
    """
    row = connection.execute(
        "SELECT draft_id FROM wizard_snapshots WHERE trace_id = ?",
        (trace_id,),
    ).fetchone()
    if row is not None:
        return f"draft:{row['draft_id']}", str(row["draft_id"])
    return f"trace:{trace_id}", None


def _build_generated_report(
    *,
    profile: CompanyProfile,
    catalog_root: str | Path | None,
    engine_catalog_snapshot: CatalogSnapshot | None,
    workload: WorkloadProfileResult | None,
    score_evidence: Mapping[tuple[Any, Any], DimensionEvidence] | None,
    created_at: datetime | None,
    report_id: str | None,
    saved_workload: WorkloadProfileResult | None,
) -> tuple[Report, Any, Any]:
    """Run the pinned recommendation + report builders and return all three."""
    rule_catalogs = load_rule_catalogs()
    architectures = load_architectures()
    if engine_catalog_snapshot is None:
        if catalog_root is not None:
            engine_catalog_snapshot = build_catalog_snapshot(
                catalog_root,
                snapshot_id="catalog-snapshot-stage6-test-only",
                created_at="2026-12-15T00:00:00Z",
                trace_id=profile.trace_id,
            )
        else:
            engine_catalog_snapshot = load_catalog_snapshot()
    catalogs: CatalogBundle = engine_catalog_snapshot.catalogs
    if workload is None:
        workload = saved_workload
    if workload is None:
        workload = profile_company_profile(profile)

    result = build_recommendation(
        profile,
        catalog_snapshot=engine_catalog_snapshot,
        workload=workload,
        score_evidence=score_evidence,
    )
    report = build_report(
        profile,
        result,
        rule_catalogs=rule_catalogs,
        architectures=architectures,
        catalogs=catalogs,
        engine_catalog_snapshot=engine_catalog_snapshot,
        workload=workload,
        score_evidence=score_evidence,
        created_at=created_at,
        report_id=report_id,
    )
    return report, result.recommendation, result.trace


def _snapshot_rows(report: Report) -> list[tuple[str, str, str, str, str | None, str, str]]:
    import json

    def dump(model: Any) -> str:
        return _canonical_json(model.model_dump(mode="json"))

    input_snapshot = report.input_snapshot.model_dump(mode="json")
    rule_snapshot = report.rule_snapshot.model_dump(mode="json")
    catalog_snapshot = report.catalog_snapshot.model_dump(mode="json")
    calculation_snapshot = report.calculation_snapshot.model_dump(mode="json")
    engine_payload = catalog_snapshot["content"].get("engine_catalog_snapshot")
    price_content = {"present": engine_payload is not None, "catalog_snapshot": engine_payload}
    formula_content = {
        "present": True,
        "formula_versions": [
            {
                "formula_id": ref.formula_id,
                "formula_version": ref.formula_version,
            }
            for ref in report.version_stamp.formula_versions
        ],
        "calculation": {
            "formula_id": report.calculation_snapshot.formula_id,
            "formula_version": report.calculation_snapshot.formula_version,
        },
    }
    created_at = report.created_at.isoformat()
    rows: list[tuple[str, str, str, str, str | None, str, str]] = [
        (
            report.id,
            "input",
            report.input_snapshot.snapshot_id,
            report.input_snapshot.schema_version,
            report.input_snapshot.canonical_sha256,
            dump(report.input_snapshot),
            created_at,
        ),
        (
            report.id,
            "rule",
            report.rule_snapshot.snapshot_id,
            report.rule_snapshot.schema_version,
            report.rule_snapshot.content_sha256,
            dump(report.rule_snapshot),
            created_at,
        ),
        (
            report.id,
            "catalog",
            report.catalog_snapshot.snapshot_id,
            report.catalog_snapshot.schema_version,
            report.catalog_snapshot.content_sha256,
            dump(report.catalog_snapshot),
            created_at,
        ),
        (
            report.id,
            "calculation",
            report.calculation_snapshot.snapshot_id,
            report.calculation_snapshot.schema_version,
            canonical_json_digest(calculation_snapshot),
            dump(report.calculation_snapshot),
            created_at,
        ),
        (
            report.id,
            "price",
            (engine_payload["snapshot_id"] if engine_payload is not None else "price-snapshot-none"),
            report.catalog_snapshot.schema_version,
            canonical_json_digest(price_content),
            _canonical_json(price_content),
            created_at,
        ),
        (
            report.id,
            "formula",
            "formula-snapshot-"
            + canonical_json_digest(formula_content).split(":", 1)[-1][:16],
            report.schema_version,
            canonical_json_digest(formula_content),
            _canonical_json(formula_content),
            created_at,
        ),
    ]
    if report.provenance is not None:
        provenance_payload = report.provenance.model_dump(mode="json")
        provenance_json = _canonical_json(provenance_payload)
        provenance_digest = canonical_json_digest(provenance_payload)
        rows.append(
            (
                report.id,
                "calibration",
                "prov-" + provenance_digest.split(":", 1)[-1][:16],
                report.provenance.schema_version,
                provenance_digest,
                provenance_json,
                created_at,
            )
        )
    return rows


def _db_row_to_record(
    connection: Any, row: Any, *, persist_staleness: bool
) -> dict[str, Any]:
    import json

    try:
        report_payload = json.loads(row["report_json"])
        report = Report.model_validate(report_payload)
    except (TypeError, ValueError, ValidationError) as exc:
        raise ReportStoreError("stored report failed contract validation") from exc

    stale = bool(row["stale"])
    stale_reason = row["stale_reason"]
    stale_at = row["stale_at"]
    current_input_trace_id: str | None = None

    if not stale and row["draft_id"]:
        # Freshness reads fail closed: only a successful query that returns no
        # row keeps the legacy fallback below.  Storage or unexpected errors
        # propagate so the caller's unified error handling can report them
        # instead of presenting a possibly stale report as fresh.
        draft_row = connection.execute(
            "SELECT latest_snapshot_trace_id FROM wizard_drafts WHERE draft_id = ?",
            (row["draft_id"],),
        ).fetchone()
        snap_row = connection.execute(
            "SELECT trace_id FROM wizard_snapshots WHERE draft_id = ? "
            "ORDER BY draft_revision DESC, created_at DESC LIMIT 1",
            (row["draft_id"],),
        ).fetchone()
        latest = (
            (snap_row["trace_id"] if snap_row is not None else None)
            or (draft_row["latest_snapshot_trace_id"] if draft_row is not None else None)
        )
        current_input_trace_id = latest
        if latest is not None and latest != report.trace_id:
            stale = True
            stale_reason = "newer_input_snapshot_available"
    elif row["draft_id"]:
        # Stale reports still resolve the newest input trace for traceability;
        # "no row" means the column stays None, while read errors propagate.
        snap_row = connection.execute(
            "SELECT trace_id FROM wizard_snapshots WHERE draft_id = ? "
            "ORDER BY draft_revision DESC, created_at DESC LIMIT 1",
            (row["draft_id"],),
        ).fetchone()
        current_input_trace_id = (
            snap_row["trace_id"] if snap_row is not None else None
        )

    if not stale:
        newer = connection.execute(
            "SELECT report_id FROM reports WHERE input_lineage = ? AND rowid > ? LIMIT 1",
            (row["input_lineage"], row["_rowid"]),
        ).fetchone()
        if newer is not None:
            stale = True
            stale_reason = "superseded_by_newer_report"

    if stale and not row["stale"] and persist_staleness:
        stale_at = stale_at or _utc_now_iso()
        connection.execute(
            "UPDATE reports SET stale = 1, stale_reason = ?, stale_at = ? "
            "WHERE report_id = ?",
            (stale_reason, stale_at, row["report_id"]),
        )

    return {
        "report_id": row["report_id"],
        "recommendation_id": row["recommendation_id"],
        "trace_id": row["trace_id"],
        "status": report.status.value,
        "input_snapshot_id": row["input_snapshot_id"],
        "report_digest": row["report_digest"],
        "created_at": row["created_at"],
        "saved_at": row["saved_at"],
        "freshness": {
            "stale": stale,
            "stale_reason": stale_reason,
            "stale_at": stale_at,
            "is_latest_for_input": not stale,
            "current_input_trace_id": current_input_trace_id,
        },
        "report": report.model_dump(mode="json"),
        "downloads": {
            "json": f"/api/v1/reports/{row['report_id']}/download?format=json",
            "html": f"/api/v1/reports/{row['report_id']}/download?format=html",
        },
    }


def generate_and_save_report(
    db_path: str | Path,
    trace_id: str,
    *,
    catalog_root: str | Path | None = None,
    engine_catalog_snapshot: CatalogSnapshot | None = None,
    workload: WorkloadProfileResult | None = None,
    score_evidence: Mapping[tuple[Any, Any], DimensionEvidence] | None = None,
    created_at: datetime | None = None,
    report_id: str | None = None,
) -> dict[str, Any]:
    """Generate a report for a saved profile snapshot and persist it.

    Returns the report view (report JSON + freshness + download links).
    Repeated calls for the same input snapshot and pinned snapshots return the
    existing persisted row without changing its ``created_at``/``saved_at``.
    """
    profile = load_profile_for_recommendation(db_path, trace_id)
    saved_workload = _load_saved_workload(db_path, trace_id)
    report, recommendation, trace = _build_generated_report(
        profile=profile,
        catalog_root=catalog_root,
        engine_catalog_snapshot=engine_catalog_snapshot,
        workload=workload,
        score_evidence=score_evidence,
        created_at=created_at,
        report_id=report_id,
        saved_workload=saved_workload,
    )

    report_json = _canonical_json(report.model_dump(mode="json"))
    digest = report_digest(report)
    recommendation_json = _canonical_json(recommendation.model_dump(mode="json"))
    trace_json = _canonical_json(trace.model_dump(mode="json"))

    with open_connection(db_path) as connection:
        existing = connection.execute(
            _SELECT_REPORT_SQL, (report.id,)
        ).fetchone()
        if existing is not None:
            existing_doc = _strip_created_at(
                Report.model_validate(__import__("json").loads(existing["report_json"]))
                .model_dump(mode="json")
            )
            generated_doc = _strip_created_at(report.model_dump(mode="json"))
            if _canonical_json(existing_doc) != _canonical_json(generated_doc):
                raise ReportStoreError(
                    "existing report row does not match the deterministically "
                    "computed report for this input snapshot"
                )
            return _db_row_to_record(connection, existing, persist_staleness=True)

        lineage, draft_id = _lineage_for_connection(connection, profile.trace_id)
        saved_at = _utc_now_iso()
        connection.execute(
            _INSERT_REPORT_SQL,
            (
                report.id,
                recommendation.id,
                profile.trace_id,
                report.status.value,
                report.input_snapshot.snapshot_id,
                report.input_snapshot.canonical_sha256,
                lineage,
                draft_id,
                report_json,
                recommendation_json,
                trace_json,
                digest,
                report.created_at.isoformat(),
                saved_at,
            ),
        )
        for row in _snapshot_rows(report):
            connection.execute(_INSERT_SNAPSHOT_SQL, row)
        connection.execute(
            "UPDATE reports SET stale = 1, stale_reason = ?, stale_at = ? "
            "WHERE input_lineage = ? AND report_id <> ? AND stale = 0",
            (
                "superseded_by_newer_input",
                _utc_now_iso(),
                lineage,
                report.id,
            ),
        )
        stored = connection.execute(
            _SELECT_REPORT_SQL, (report.id,)
        ).fetchone()
        if stored is None:  # pragma: no cover - defensive
            raise ReportStoreError("report insert could not be read back")
        return _db_row_to_record(connection, stored, persist_staleness=True)


def get_report_record(
    db_path: str | Path, report_id: str
) -> dict[str, Any] | None:
    """Return the report view (report + freshness), or ``None`` when absent."""
    if not isinstance(report_id, str):
        raise TypeError("get_report_record expects a string report_id")
    with open_connection(db_path) as connection:
        row = connection.execute(_SELECT_REPORT_SQL, (report_id,)).fetchone()
        if row is None:
            return None
        return _db_row_to_record(connection, row, persist_staleness=True)


def get_report(db_path: str | Path, report_id: str) -> dict[str, Any] | None:
    """Return the persisted Report JSON document, or ``None`` when absent."""
    record = get_report_record(db_path, report_id)
    return None if record is None else record["report"]


def list_reports(
    db_path: str | Path,
    *,
    trace_id: str | None = None,
    include_stale: bool = True,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List report summaries, newest first (optionally for one input trace)."""
    limit = max(1, min(int(limit), 200))
    sql = (
        "SELECT rowid AS _rowid, * FROM reports "
        + ("WHERE trace_id = ? " if trace_id is not None else "")
        + "ORDER BY rowid DESC LIMIT ?"
    )
    params: tuple[Any, ...] = (
        (trace_id, limit) if trace_id is not None else (limit,)
    )
    with open_connection(db_path) as connection:
        rows = connection.execute(sql, params).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            record = _db_row_to_record(connection, row, persist_staleness=True)
            if not include_stale and record["freshness"]["stale"]:
                continue
            items.append(
                {
                    "report_id": record["report_id"],
                    "recommendation_id": record["recommendation_id"],
                    "trace_id": record["trace_id"],
                    "status": record["status"],
                    "created_at": record["created_at"],
                    "saved_at": record["saved_at"],
                    "freshness": record["freshness"],
                    "downloads": record["downloads"],
                    "title": record["report"]["title"],
                }
            )
        return items


def mark_report_stale(
    db_path: str | Path, report_id: str, reason: str
) -> bool:
    """Mark one report stale (idempotent).  Returns False when absent."""
    with open_connection(db_path) as connection:
        row = connection.execute(
            "SELECT report_id FROM reports WHERE report_id = ?", (report_id,)
        ).fetchone()
        if row is None:
            return False
        connection.execute(
            "UPDATE reports SET stale = 1, stale_reason = COALESCE(stale_reason, ?), "
            "stale_at = COALESCE(stale_at, ?) WHERE report_id = ?",
            (reason, _utc_now_iso(), report_id),
        )
        return True


def load_report_snapshots(
    db_path: str | Path, report_id: str
) -> dict[str, dict[str, Any]]:
    """Load the four persisted snapshot documents for ``report_id``.

    Raises :class:`ReportNotFoundError` when the report does not exist.

    Raises :class:`ReportSnapshotMissingError` when any of the input, rule,
    catalog or calculation snapshots is absent.
    """
    import json

    with open_connection(db_path) as connection:
        report_row = connection.execute(
            "SELECT report_id FROM reports WHERE report_id = ?", (report_id,)
        ).fetchone()
        if report_row is None:
            raise ReportNotFoundError(report_id)
        rows = connection.execute(
            "SELECT kind, snapshot_id, schema_version, content_sha256, snapshot_json "
            "FROM report_snapshots WHERE report_id = ?",
            (report_id,),
        ).fetchall()
    snapshots: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            snapshots[row["kind"]] = {
                "snapshot_id": row["snapshot_id"],
                "schema_version": row["schema_version"],
                "content_sha256": row["content_sha256"],
                "snapshot": json.loads(row["snapshot_json"]),
            }
        except (TypeError, ValueError) as exc:
            raise ReportStoreError(
                f"stored {row['kind']} snapshot is not valid JSON"
            ) from exc
    missing = tuple(kind for kind in REPORT_SNAPSHOT_KINDS if kind not in snapshots)
    if missing:
        raise ReportSnapshotMissingError(report_id, missing)
    return snapshots


def load_report_context(
    db_path: str | Path, report_id: str
) -> dict[str, Any]:
    """Rebuild the deterministic recompute inputs from persisted snapshots.

    Never falls back to the current catalog files: everything comes from the
    saved snapshots.  Raises when snapshots are missing or fail validation.
    """
    record = get_report_record(db_path, report_id)
    if record is None:
        raise ReportNotFoundError(report_id)
    report = Report.model_validate(record["report"])
    snapshots = load_report_snapshots(db_path, report_id)

    try:
        from app.schemas.report import CatalogSnapshot as ReportCatalogSnapshot
        from app.schemas.report import InputSnapshot, RuleSnapshot

        input_payload = snapshots["input"]["snapshot"]
        input_snapshot = InputSnapshot.model_validate(input_payload)
        rule_snapshot = RuleSnapshot.model_validate(snapshots["rule"]["snapshot"])
        catalog_snapshot = ReportCatalogSnapshot.model_validate(
            snapshots["catalog"]["snapshot"]
        )

        profile = CompanyProfile.model_validate(input_snapshot.profile)
        if canonical_json_digest(profile.model_dump(mode="json")) != input_snapshot.canonical_sha256:
            raise ReportStoreError("input snapshot canonical digest mismatch")
        if input_snapshot.snapshot_id != report.input_snapshot.snapshot_id:
            raise ReportStoreError("input snapshot id does not match the report")
        if rule_snapshot.snapshot_id != report.rule_snapshot.snapshot_id:
            raise ReportStoreError("rule snapshot id does not match the report")
        if catalog_snapshot.snapshot_id != report.catalog_snapshot.snapshot_id:
            raise ReportStoreError("catalog snapshot id does not match the report")
        if canonical_json_digest(rule_snapshot.content) != rule_snapshot.content_sha256:
            raise ReportStoreError("rule snapshot content digest mismatch")
        if canonical_json_digest(catalog_snapshot.content) != catalog_snapshot.content_sha256:
            raise ReportStoreError("catalog snapshot content digest mismatch")
        price_snapshot = snapshots["price"]["snapshot"]
        if price_snapshot.get("catalog_snapshot") != catalog_snapshot.content.get(
            "engine_catalog_snapshot"
        ):
            raise ReportStoreError("price snapshot does not match the catalog snapshot")
        formula_snapshot = snapshots["formula"]["snapshot"]
        expected_formula_versions = [
            {
                "formula_id": ref.formula_id,
                "formula_version": ref.formula_version,
            }
            for ref in report.version_stamp.formula_versions
        ]
        if formula_snapshot.get("formula_versions") != expected_formula_versions:
            raise ReportStoreError("formula snapshot does not match the report")
        if formula_snapshot.get("calculation") != {
            "formula_id": report.calculation_snapshot.formula_id,
            "formula_version": report.calculation_snapshot.formula_version,
        }:
            raise ReportStoreError("formula snapshot does not match the calculation snapshot")
        calculation_snapshot_payload = snapshots["calculation"]["snapshot"]
        if calculation_snapshot_payload != report.calculation_snapshot.model_dump(
            mode="json"
        ):
            raise ReportStoreError(
                "calculation snapshot does not match the stored report"
            )
        calibration_snapshot = snapshots.get("calibration")
        if report.provenance is not None:
            if calibration_snapshot is None:
                raise ReportStoreError(
                    "calibration snapshot is missing for a calibrated report"
                )
            expected_provenance = report.provenance.model_dump(mode="json")
            if calibration_snapshot["snapshot"] != expected_provenance:
                raise ReportStoreError(
                    "calibration snapshot does not match the stored report provenance"
                )
            expected_digest = canonical_json_digest(expected_provenance)
            if calibration_snapshot["content_sha256"] != expected_digest:
                raise ReportStoreError(
                    "calibration snapshot content digest mismatch"
                )
            expected_snapshot_id = (
                "prov-" + expected_digest.split(":", 1)[-1][:16]
            )
            if calibration_snapshot["snapshot_id"] != expected_snapshot_id:
                raise ReportStoreError("calibration snapshot id mismatch")
            if (
                calibration_snapshot["schema_version"]
                != report.provenance.schema_version
            ):
                raise ReportStoreError("calibration snapshot schema version mismatch")
        elif calibration_snapshot is not None:
            raise ReportStoreError(
                "report without provenance must not carry a calibration snapshot"
            )

        rule_content = rule_snapshot.content
        catalog_content = catalog_snapshot.content
        rule_catalogs = RuleCatalogSet.model_validate(rule_content["rule_catalogs"])
        architectures = ArchitectureCatalog.model_validate(
            catalog_content["architectures"]
        )
        catalogs = CatalogBundle.model_validate(catalog_content["catalogs"])
        engine_payload = catalog_content.get("engine_catalog_snapshot")
        engine_catalog_snapshot = (
            CatalogSnapshot.model_validate(engine_payload)
            if engine_payload is not None
            else None
        )
        workload_payload = catalog_content.get("workload")
        workload = (
            WorkloadProfileResult.model_validate(workload_payload)
            if workload_payload is not None
            else None
        )
        from app.services.report_engine import deserialize_score_evidence

        score_evidence = deserialize_score_evidence(
            catalog_content.get("score_evidence")
        )
    except ReportStoreError:
        raise
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise ReportStoreError(
            "stored report snapshot is incomplete or failed contract validation"
        ) from exc

    return {
        "report": report,
        "profile": profile,
        "rule_catalogs": rule_catalogs,
        "architectures": architectures,
        "catalogs": catalogs,
        "engine_catalog_snapshot": engine_catalog_snapshot,
        "workload": workload,
        "score_evidence": score_evidence,
        "provenance": report.provenance,
        "calibration_snapshot": calibration_snapshot,
    }
