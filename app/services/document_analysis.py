"""Stage-5 document analysis import and draft-input integration.

This module turns a validated :class:`DocumentProfile` into:

* a mapped ``analysis_result_confirmation.measured`` summary (via the
  contract-owned :func:`to_analysis_result_summary` mapping),
* a completion status / effective confidence that reflects failed or skipped
  files,
* an immutable analysis record (persisted by
  :mod:`app.services.document_analysis_store`) bound to a wizard draft, and
* a sanitized :class:`DocumentAnalysisInput` consumed by the workload
  estimator for the versioned ``document_analysis`` estimate block.

Importing never reads the server filesystem: the request body is the
statistics JSON itself and ``sample.source_label`` is the only "source" value
persisted.  The import creates a draft-level input revision (revision bump)
and marks previous snapshots stale; submitted snapshots and recommendations
are never modified in place.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from app.db.connection import open_connection
from app.schemas.common import Confidence, canonical_json_digest
from app.schemas.document_profile import (
    DocumentProfile,
    FieldBasis,
    ReadStatus,
    to_analysis_result_summary,
)
from app.schemas.workload_profile import (
    DocumentAnalysisChunkTrial,
    DocumentAnalysisCounts,
    DocumentAnalysisInput,
    DocumentAnalysisSampling,
    DocumentAnalysisTokenEstimate,
)
from app.services.document_analysis_store import (
    get_analysis_record,
    get_latest_analysis_record,
    insert_analysis_record,
    list_analysis_records,
    record_exists,
)

__all__ = [
    "DOCUMENT_ANALYSIS_STALE_REASON",
    "DocumentAnalysisConflictError",
    "DocumentAnalysisInvalidError",
    "DocumentAnalysisNotFoundError",
    "build_completion_status",
    "build_document_analysis_input",
    "effective_confidence",
    "get_analysis",
    "import_document_profile",
    "list_analyses",
    "map_measured_summary",
    "merge_measured_into_sample",
]

#: Stale reason recorded on snapshots invalidated by a document-profile import.
DOCUMENT_ANALYSIS_STALE_REASON = "document_analysis_imported"

_DOCUMENT_TOTAL_TOKENS_BASIS = "chunk_trial.token_estimate"
_SAFE_COMPLETION_MESSAGE = "document analysis could not be applied to the draft"


class DocumentAnalysisError(Exception):
    """Base class for document-analysis service errors."""


class DocumentAnalysisInvalidError(DocumentAnalysisError):
    """The profile could not be mapped/aggregated into analysis statistics."""


class DocumentAnalysisConflictError(DocumentAnalysisError):
    """The import conflicts with the current draft state or an existing record."""

    def __init__(self, message: str = "Document analysis import conflicts with the draft state."):
        self.message = message
        super().__init__(message)


class DocumentAnalysisNotFoundError(DocumentAnalysisError):
    """The requested analysis record does not exist for the draft."""

    def __init__(self, draft_id: str, analysis_id: str):
        self.draft_id = draft_id
        self.analysis_id = analysis_id
        self.message = "Document analysis record not found."
        super().__init__(self.message)


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


# ---------------------------------------------------------------------------
# Profile -> sanitized statistics
# ---------------------------------------------------------------------------
def _language_key(summary_dump: Mapping[str, Any]) -> str | None:
    raw = summary_dump.get("languages") or []
    values: list[str] = []
    for item in raw:
        if isinstance(item, str):
            values.append(item)
        elif isinstance(item, Mapping) and isinstance(item.get("value"), str):
            values.append(item["value"])
    if not values:
        return None
    languages = set(values)
    if "unknown" in languages:
        return None
    if "other" in languages:
        return "other"
    if "chinese_english_mixed" in languages or {"chinese", "english"} <= languages:
        return "chinese_english_mixed"
    if "chinese" in languages:
        return "chinese"
    if "english" in languages:
        return "english"
    return None


def build_document_analysis_input(
    profile: DocumentProfile | Mapping[str, Any],
) -> DocumentAnalysisInput:
    """Build the sanitized workload input from a contract-valid profile."""
    if not isinstance(profile, DocumentProfile):
        try:
            profile = DocumentProfile.model_validate(profile)
        except ValidationError as exc:
            raise DocumentAnalysisInvalidError(
                "stored document profile failed validation"
            ) from exc

    counts = profile.counts
    parsed = [
        record
        for record in profile.files
        if record.read_status is ReadStatus.PARSED and record.metrics is not None
    ]
    sample_successful_files = min(len(parsed), counts.succeeded)
    sample_text_chars = 0
    sample_page_count = 0
    for record in parsed:
        metrics = record.metrics
        assert metrics is not None
        if metrics.text_chars is not None:
            sample_text_chars += int(metrics.text_chars)
        if metrics.page_count is not None:
            sample_page_count += int(metrics.page_count)

    trial = profile.chunk_trial
    token_estimate: DocumentAnalysisTokenEstimate | None = None
    if trial.token_estimate is not None:
        token_estimate = DocumentAnalysisTokenEstimate(
            lower=float(trial.token_estimate.total_tokens_lower),
            estimate=float(trial.token_estimate.total_tokens_estimate),
            upper=float(trial.token_estimate.total_tokens_upper),
        )
    chunk_trial = DocumentAnalysisChunkTrial(
        basis=trial.basis.value,
        sampled_file_count=int(trial.sampled_file_count),
        total_chunks=int(trial.total_chunks) if trial.total_chunks is not None else None,
        chunks_per_file_mean=(
            float(trial.chunks_per_file_mean)
            if trial.chunks_per_file_mean is not None
            else None
        ),
        token_estimate=token_estimate,
    )

    summary = to_analysis_result_summary(profile)
    summary_dump = summary.model_dump(mode="json")
    sample = profile.sample
    extrapolation = profile.extrapolation
    coverage_ratio = float(extrapolation.coverage.coverage_ratio)
    try:
        return DocumentAnalysisInput(
            analysis_id=profile.envelope.analysis_id,
            analysis_trace_id=profile.envelope.trace_id,
            analyzer_formula_id=extrapolation.formula_id,
            analyzer_formula_version=extrapolation.formula_version,
            analyzer_expression=extrapolation.expression,
            analyzer_assumptions=tuple(extrapolation.assumptions),
            counts=DocumentAnalysisCounts(
                discovered=int(counts.discovered),
                selected=int(counts.selected),
                succeeded=int(counts.succeeded),
                failed=int(counts.failed),
                skipped=int(counts.skipped),
            ),
            coverage_ratio=coverage_ratio,
            sampling=DocumentAnalysisSampling(
                source_label=sample.source_label,
                source_mode=sample.source_mode.value,
                representativeness=sample.representativeness.value,
                selection_method=sample.selection_method.value,
            ),
            confidence=extrapolation.confidence,
            chunk_trial=chunk_trial,
            sample_text_chars=float(sample_text_chars),
            sample_page_count=sample_page_count,
            sample_successful_files=sample_successful_files,
            language_key=_language_key(summary_dump),
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise DocumentAnalysisInvalidError(
            "document profile statistics could not be aggregated"
        ) from exc


def effective_confidence(profile: DocumentProfile) -> Confidence:
    """Lower the analyzer confidence when files failed to parse."""
    base = Confidence(profile.extrapolation.confidence)
    counts = profile.counts
    if counts.succeeded == 0 or counts.selected == 0:
        return Confidence.LOW
    failure_ratio = counts.failed / counts.selected
    if counts.failed > 0 or failure_ratio > 0:
        if base is Confidence.HIGH:
            return Confidence.MEDIUM
        return base
    return base


def build_completion_status(profile: DocumentProfile) -> dict[str, Any]:
    """Return completion/confidence metadata reflecting failed files."""
    counts = profile.counts
    if counts.succeeded == 0:
        overall = "failed"
    elif counts.failed > 0:
        overall = "partial_failure"
    else:
        overall = "complete"
    confidence = effective_confidence(profile)
    return {
        "overall_status": overall,
        "completion_status": overall,
        "selected_files": int(counts.selected),
        "succeeded_files": int(counts.succeeded),
        "failed_files": int(counts.failed),
        "skipped_files": int(counts.skipped),
        "failed_file_count": int(counts.failed),
        "warnings_count": len(profile.warnings),
        "limitations_count": len(profile.limitations),
        "confidence": confidence.value,
    }


def map_measured_summary(profile: DocumentProfile) -> dict[str, Any]:
    """Map a profile onto ``analysis_result_confirmation.measured``."""
    try:
        summary = to_analysis_result_summary(profile)
        return summary.model_dump(mode="json")
    except (ValidationError, ValueError, TypeError, AttributeError) as exc:
        raise DocumentAnalysisInvalidError(
            "analysis result summary could not be derived from the profile"
        ) from exc


def merge_measured_into_sample(
    existing_sample: Any, profile: DocumentProfile
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Return ``(new_sample, measured, manual_estimate_preserved)``.

    The measured summary is replaced as a whole.  Manually corrected fields
    live in ``manual_estimate`` and are kept untouched: measured data never
    overwrites the operator's corrections.
    """
    measured = map_measured_summary(profile)
    sample = dict(existing_sample) if isinstance(existing_sample, Mapping) else {}
    existing_confirmation = sample.get("analysis_result_confirmation")
    confirmation = (
        dict(existing_confirmation)
        if isinstance(existing_confirmation, Mapping)
        else {}
    )
    manual_preserved = confirmation.get("manual_estimate") is not None
    confirmation["confirmed"] = True
    confirmation["measured"] = measured
    if not manual_preserved:
        # Keep the confirmation shape valid: measured is sufficient; do not
        # invent a manual estimate.
        confirmation.pop("manual_estimate", None)
    sample.update(
        {
            "sample_provided": "import_now",
            "sample_source": {
                "selection_mode": profile.sample.source_mode.value,
                "path": profile.sample.source_label,
            },
            "sample_representativeness": profile.sample.representativeness.value,
            "sample_selection_method": profile.sample.selection_method.value,
            "local_processing_acknowledged": True,
            "analysis_result_confirmation": confirmation,
        }
    )
    return sample, measured, manual_preserved


# ---------------------------------------------------------------------------
# Read APIs
# ---------------------------------------------------------------------------
def _draft_revision(connection: Any, draft_id: str) -> int:
    row = connection.execute(
        "SELECT revision FROM wizard_drafts WHERE draft_id = ?", (draft_id,)
    ).fetchone()
    if row is None:
        from app.services.wizard_store import WizardDraftNotFoundError

        raise WizardDraftNotFoundError(draft_id)
    return int(row["revision"])


def _public_record(record: Mapping[str, Any], *, current: bool, include_profile: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "draft_id": record["draft_id"],
        "analysis_id": record["analysis_id"],
        "trace_id": record["trace_id"],
        "schema_version": record["schema_version"],
        "tool_version": record["tool_version"],
        "source_label": record["source_label"],
        "source_mode": record["source_mode"],
        "representativeness": record["representativeness"],
        "selection_method": record["selection_method"],
        "imported_at": record["imported_at"],
        "draft_revision": record["draft_revision"],
        "completion_status": record["completion_status"],
        "confidence": record["confidence"],
        "completion": record["completion"],
        "summary": record["summary"],
        "current": current,
    }
    if include_profile:
        payload["profile"] = record["profile"]
    return payload


def list_analyses(db_path: str | Path, draft_id: str) -> dict[str, Any]:
    """List immutable analysis records for a draft, newest first."""
    with open_connection(db_path) as connection:
        revision = _draft_revision(connection, draft_id)
        records = list_analysis_records(connection, draft_id)
    items = [
        _public_record(record, current=index == 0, include_profile=False)
        for index, record in enumerate(records)
    ]
    return {
        "draft_id": draft_id,
        "revision": revision,
        "latest_analysis_id": records[0]["analysis_id"] if records else None,
        "items": items,
    }


def get_analysis(db_path: str | Path, draft_id: str, analysis_id: str) -> dict[str, Any]:
    """Return one immutable analysis record including the original profile."""
    if not isinstance(draft_id, str) or not isinstance(analysis_id, str):
        raise TypeError("get_analysis expects string identifiers")
    with open_connection(db_path) as connection:
        revision = _draft_revision(connection, draft_id)
        record = get_analysis_record(
            connection, draft_id=draft_id, analysis_id=analysis_id
        )
        if record is None:
            raise DocumentAnalysisNotFoundError(draft_id, analysis_id)
        latest = get_latest_analysis_record(connection, draft_id)
    payload = _public_record(
        record,
        current=latest is not None and latest["analysis_id"] == analysis_id,
        include_profile=True,
    )
    payload["revision"] = revision
    return payload


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
def import_document_profile(
    db_path: str | Path,
    draft_id: str,
    profile: DocumentProfile,
    *,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Bind a validated DocumentProfile to a draft as a new input revision.

    The operation is atomic: the immutable analysis record is appended, the
    draft sample receives the mapped measured summary (manual corrections are
    preserved) and the revision is bumped.  Existing snapshots stay untouched
    but are marked stale with :data:`DOCUMENT_ANALYSIS_STALE_REASON`.
    """
    if not isinstance(draft_id, str):
        raise TypeError("import_document_profile expects a string draft_id")
    if not isinstance(profile, DocumentProfile):
        raise DocumentAnalysisInvalidError("document profile must be validated first")
    if expected_revision is not None and (
        isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
    ):
        raise DocumentAnalysisConflictError("expected_revision must be an integer")

    from app.services import wizard_store as ws

    envelope = profile.envelope
    analysis_id = envelope.analysis_id
    try:
        completion = build_completion_status(profile)
        confidence = Confidence(completion["confidence"])
    except (ValidationError, ValueError, TypeError) as exc:
        raise DocumentAnalysisInvalidError(
            "document profile completion status could not be derived"
        ) from exc

    with open_connection(db_path) as connection:
        row = ws._load_draft_row(connection, draft_id)
        status = row["status"]
        if status == "submitting":
            raise ws.WizardStateConflictError(draft_id, status)
        current_revision = int(row["revision"])
        if expected_revision is not None and expected_revision != current_revision:
            raise ws.WizardRevisionConflictError(draft_id, current_revision)
        if record_exists(connection, draft_id=draft_id, analysis_id=analysis_id):
            raise DocumentAnalysisConflictError(
                "An analysis with this analysis_id already exists for this draft."
            )

        existing = ws._parse_draft_data(row)
        try:
            new_sample, measured, manual_preserved = merge_measured_into_sample(
                existing.get("sample"), profile
            )
        except DocumentAnalysisInvalidError:
            raise
        except (ValidationError, ValueError, TypeError) as exc:
            raise DocumentAnalysisInvalidError(
                "document analysis result could not be mapped"
            ) from exc

        merged = dict(existing)
        merged["sample"] = new_sample
        try:
            validated_new = ws._validate_draft_data(merged)
        except ws.WizardDraftInvalidError as exc:
            raise DocumentAnalysisConflictError(_SAFE_COMPLETION_MESSAGE) from exc

        new_revision = current_revision + 1
        now = _utc_now_iso()
        cursor = connection.execute(
            """
            UPDATE wizard_drafts
            SET draft_data_json = ?, revision = revision + 1,
                status = 'editing', updated_at = ?
            WHERE draft_id = ? AND revision = ? AND status IN ('editing', 'submitted')
            """,
            (_canonical_json(validated_new), now, draft_id, current_revision),
        )
        if cursor.rowcount != 1:
            fresh = ws._load_draft_row(connection, draft_id)
            if fresh["status"] == "submitting":
                raise ws.WizardStateConflictError(draft_id, fresh["status"])
            raise ws.WizardRevisionConflictError(draft_id, int(fresh["revision"]))

        # Old snapshots stay immutable rows; only their stale marker changes.
        connection.execute(
            """
            UPDATE wizard_snapshots
            SET stale = 1, stale_reason = ?
            WHERE draft_id = ? AND stale = 0
            """,
            (DOCUMENT_ANALYSIS_STALE_REASON, draft_id),
        )

        try:
            insert_analysis_record(
                connection,
                draft_id=draft_id,
                analysis_id=analysis_id,
                trace_id=envelope.trace_id,
                schema_version=envelope.schema_version,
                tool_version=envelope.tool_version,
                source_label=profile.sample.source_label,
                source_mode=profile.sample.source_mode.value,
                representativeness=profile.sample.representativeness.value,
                selection_method=profile.sample.selection_method.value,
                imported_at=now,
                draft_revision=new_revision,
                completion_status=completion["overall_status"],
                confidence=confidence.value,
                status=completion,
                summary=measured,
                profile=profile.model_dump(mode="json"),
            )
        except Exception as exc:  # sqlite3.Error / integrity failures
            raise DocumentAnalysisConflictError(
                "Document analysis record could not be persisted."
            ) from exc

        fresh = ws._load_draft_row(connection, draft_id)
        snapshot = ws._load_latest_snapshot(connection, fresh)
        draft_payload = ws._build_draft_payload(fresh, snapshot)

    analysis_payload = {
        "draft_id": draft_id,
        "analysis_id": analysis_id,
        "trace_id": envelope.trace_id,
        "schema_version": envelope.schema_version,
        "tool_version": envelope.tool_version,
        "source_label": profile.sample.source_label,
        "source_mode": profile.sample.source_mode.value,
        "representativeness": profile.sample.representativeness.value,
        "selection_method": profile.sample.selection_method.value,
        "imported_at": now,
        "draft_revision": new_revision,
        "completion_status": completion["overall_status"],
        "confidence": confidence.value,
        "completion": completion,
        "summary": measured,
        "current": True,
    }
    return {
        "draft_id": draft_id,
        "revision": new_revision,
        "analysis_id": analysis_id,
        "trace_id": envelope.trace_id,
        "status": completion["overall_status"],
        "confidence": confidence.value,
        "completion": completion,
        "source_label": profile.sample.source_label,
        "measured": measured,
        "manual_estimate_preserved": manual_preserved,
        "analysis": analysis_payload,
        "draft": draft_payload,
    }
