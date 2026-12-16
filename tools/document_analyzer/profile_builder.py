"""Assemble the versioned DocumentProfile JSON from an analysis run."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from .chunking import run_chunk_trial
from .config import TOOL_VERSION, AnalyzerConfig
from .discovery import discover, sample_population
from .extract import extract_file
from .extrapolation import build_extrapolation
from .metrics import build_metrics

SCHEMA_VERSION = "1.0.0"
FORMAT_ORDER = (
    "pdf",
    "word",
    "ppt",
    "excel",
    "txt_markdown",
    "html",
    "image_scan",
    "email",
    "other",
    "unknown",
)

HIGH_SEVERITY_CODES = frozenset(
    {
        "file_analysis_failures",
        "scan_entry_limit_reached",
    }
)
LOW_SEVERITY_CODES = frozenset(
    {
        "files_skipped",
        "excluded_rule_files",
        "max_selected_files_reached",
        "formulas_not_evaluated",
        "directory_permission_denied",
        "directory_unreadable",
    }
)


def _severity(code: str) -> str:
    if code in HIGH_SEVERITY_CODES:
        return "high"
    if code in LOW_SEVERITY_CODES:
        return "low"
    return "medium"


def _dedupe_warnings(
    items: list[tuple[str, str]], max_items: int = 50
) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for code, message in items:
        key = (code, message)
        if key in seen:
            continue
        seen.add(key)
        if len(result) >= max_items:
            break
        result.append({"code": code, "message": message, "severity": _severity(code)})
    return result


def _created_at(cfg: AnalyzerConfig) -> str:
    if cfg.created_at:
        parsed = datetime.fromisoformat(cfg.created_at.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def analyze(cfg: AnalyzerConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run discovery, sampling, extraction, chunk trial and extrapolation."""
    warnings: list[tuple[str, str]] = []
    discovered = discover(cfg)
    warnings.extend(discovered.warnings)
    sampling = sample_population(discovered, cfg)
    warnings.extend(sampling.warnings)

    records: list[dict[str, Any]] = []
    docs = []
    succeeded = failed = skipped = 0
    for candidate in sampling.selected:
        extracted = extract_file(
            candidate.path,
            extension=candidate.extension,
            detected_format=candidate.detected_format,
            legacy=candidate.legacy,
            encrypted_or_ole=candidate.encrypted_or_ole,
            size_bytes=candidate.size_bytes,
            metadata_error=candidate.metadata_error,
            cfg=cfg,
        )
        final_format = extracted.detected_format or candidate.detected_format
        final_size = extracted.size_bytes if extracted.size_bytes is not None else candidate.size_bytes
        if extracted.status == "parsed" and extracted.doc is not None:
            succeeded += 1
            doc = extracted.doc
            metrics = build_metrics(doc)
            page_sample = doc.page_sample
            record = {
                "extension": candidate.extension,
                "detected_format": final_format,
                "size_bytes": final_size,
                "read_status": "parsed",
                "failure_reason": None,
                "metrics": metrics,
                "page_sample": page_sample,
            }
            records.append(record)
            docs.append(doc)
            warnings.extend(extracted.warnings)
        elif extracted.status == "failed":
            failed += 1
            records.append(
                {
                    "extension": candidate.extension,
                    "detected_format": final_format,
                    "size_bytes": final_size,
                    "read_status": "failed",
                    "failure_reason": extracted.reason or "other",
                    "metrics": None,
                    "page_sample": None,
                }
            )
        else:
            skipped += 1
            records.append(
                {
                    "extension": candidate.extension,
                    "detected_format": final_format,
                    "size_bytes": final_size,
                    "read_status": "skipped",
                    "failure_reason": extracted.reason or "skipped_by_rule",
                    "metrics": None,
                    "page_sample": None,
                }
            )

    selected_total = len(records)
    discovered_total = discovered.discovered_files

    # Format distribution over selected files (deterministic enum order).
    format_counts: dict[str, list[int]] = {}
    for record in records:
        fmt = record["detected_format"]
        slot = format_counts.setdefault(fmt, [0, 0])
        slot[0] += 1
        slot[1] += int(record["size_bytes"])
    format_distribution = [
        {"format": fmt, "file_count": format_counts[fmt][0], "total_bytes": format_counts[fmt][1]}
        for fmt in FORMAT_ORDER
        if fmt in format_counts
    ]

    chunk_trial, chunk_warnings = run_chunk_trial(docs, cfg)
    warnings.extend(chunk_warnings)

    unknown_text_files = sum(
        1
        for doc in docs
        if doc.scan_classification in ("scanned", "image_based") and not doc.text.strip()
    )
    page_sampled_files = sum(1 for doc in docs if doc.sampled_pages)

    extrapolation, limitations, extra_warnings, confidence = build_extrapolation(
        cfg=cfg,
        candidate_total=sampling.candidate_total,
        selected_records=records,
        failed_count=failed,
        skipped_count=skipped,
        chunk_trial=chunk_trial,
        unknown_text_files=unknown_text_files,
        page_sampled_files=page_sampled_files,
        representativeness=cfg.resolved_representativeness,
        strategy=cfg.strategy,
    )
    warnings.extend(extra_warnings)

    if failed:
        warnings.append(
            (
                "file_analysis_failures",
                f"{failed} selected file(s) failed to parse; failures are recorded separately and never counted as zero-content files.",
            )
        )
    if skipped:
        warnings.append(
            (
                "files_skipped",
                f"{skipped} selected file(s) were skipped (unsupported format, legacy Office format or too large) and carry no content estimate.",
            )
        )
    if selected_total == 0 and discovered_total > 0:
        warnings.append(
            (
                "no_files_selected",
                "Candidates were discovered but none could be selected within the configured limits.",
            )
        )
    if selected_total == 0 and discovered_total == 0:
        warnings.append(
            (
                "no_documents_found",
                "No eligible documents were discovered in the selected input.",
            )
        )

    created_at = _created_at(cfg)
    identity_payload = {
        "tool_version": TOOL_VERSION,
        "config_version": cfg.config_version,
        "seed": cfg.seed,
        "source_mode": cfg.source_mode,
        "source_label": cfg.source_label,
        "created_at": created_at,
        "counts": {
            "discovered": discovered_total,
            "selected": selected_total,
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
        },
        "formats": format_distribution,
    }
    identity_digest = hashlib.sha256(
        json.dumps(identity_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    analysis_id = f"analysis-{identity_digest[:12]}"
    trace_id = f"trace-{identity_digest[:16]}"

    include_subdirectories = cfg.source_mode == "directory" and cfg.max_depth >= 1
    profile: dict[str, Any] = {
        "envelope": {
            "schema_version": SCHEMA_VERSION,
            "analysis_id": analysis_id,
            "trace_id": trace_id,
            "created_at": created_at,
            "tool_version": TOOL_VERSION,
            "config_snapshot": {
                "config_version": cfg.config_version,
                "seed": cfg.seed,
                "max_scan_entries": cfg.max_scan_entries,
                "max_selected_files": cfg.max_selected_files,
                "max_file_size_bytes": cfg.max_file_size_bytes,
                "follow_symlinks": False,
                "offline": True,
                "external_calls_enabled": False,
            },
        },
        "sample": {
            "source_mode": cfg.source_mode,
            "source_label": cfg.source_label,
            "representativeness": cfg.resolved_representativeness,
            "selection_method": sampling.selection_method,
            "read_only": True,
            "include_subdirectories": include_subdirectories,
        },
        "counts": {
            "discovered": discovered_total,
            "selected": selected_total,
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
        },
        "format_distribution": format_distribution,
        "sampling": {
            "candidate_total": sampling.candidate_total,
            "sampled_total": sampling.sampled_total,
            "not_sampled_total": sampling.not_sampled_total,
            "not_sampled_reasons": sampling.not_sampled_reasons,
            "strata": sampling.strata,
            "stratification_keys": sampling.stratification_keys,
            "seed": cfg.seed,
        },
        "files": records,
        "chunk_trial": chunk_trial,
        "extrapolation": extrapolation,
        "limitations": limitations,
        "warnings": _dedupe_warnings(warnings),
    }

    summary: dict[str, Any] = {
        "ok": True,
        # Keep the machine-readable summary free of absolute paths: the caller
        # already knows where it asked the profile to be written.
        "output": cfg.output.name,
        "analysis_id": analysis_id,
        "trace_id": trace_id,
        "counts": dict(profile["counts"]),
        "sampling": {
            "candidate_total": sampling.candidate_total,
            "sampled_total": sampling.sampled_total,
            "not_sampled_total": sampling.not_sampled_total,
            "not_sampled_reasons": sampling.not_sampled_reasons,
            "strata_count": len(sampling.strata),
            "stratification_keys": sampling.stratification_keys,
        },
        "chunk_trial_basis": chunk_trial["basis"],
        "confidence": confidence,
        "warnings_count": len(profile["warnings"]),
    }
    return profile, summary
