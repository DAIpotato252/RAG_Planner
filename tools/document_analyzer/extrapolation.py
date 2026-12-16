"""Full-corpus extrapolation from sample statistics and enterprise-provided scale.

All formulas, parameters (max 20), assumptions, coverage and confidence are
explicit.  When the enterprise did not provide a full-corpus file count the
full totals stay unknown and confidence is low; small / skewed / high-failure
samples widen the interval or drop confidence.
"""

from __future__ import annotations

import math
from typing import Any

from .config import AnalyzerConfig

FORMULA_ID = "doc_profile_extrapolation_v1"
FORMULA_VERSION = "1.0.0"
MAX_PARAMETERS = 20


def _r4(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(float(10**12), round(float(value), 4)))


def _clamp_totals(
    lower: float, estimate: float, upper: float
) -> tuple[int, int, int]:
    low = max(0, int(math.floor(lower)))
    est = max(low, int(round(estimate)))
    up = max(est, int(math.ceil(upper)))
    low = min(low, 10**12)
    est = min(est, 10**12)
    up = min(up, 10**12)
    return low, est, up


def build_extrapolation(
    *,
    cfg: AnalyzerConfig,
    candidate_total: int,
    selected_records: list[dict[str, Any]],
    failed_count: int,
    skipped_count: int,
    chunk_trial: dict[str, Any],
    unknown_text_files: int,
    page_sampled_files: int,
    representativeness: str,
    strategy: str,
) -> tuple[dict[str, Any], list[dict[str, str]], list[tuple[str, str]], str]:
    """Return (extrapolation, limitations, warnings, confidence)."""
    warnings: list[tuple[str, str]] = []
    limitations: list[dict[str, str]] = []
    assumptions: list[str] = []

    selected_count = len(selected_records)
    selected_bytes = sum(int(r["size_bytes"]) for r in selected_records)
    succeeded = [r for r in selected_records if r["read_status"] == "parsed" and r.get("metrics")]
    pages_known: list[int] = []
    text_known: list[int] = []
    for record in succeeded:
        metrics = record["metrics"]
        if metrics.get("page_count") is not None:
            pages_known.append(int(metrics["page_count"]))
        scan = metrics.get("scan_classification")
        if metrics.get("text_chars") is not None and scan not in ("scanned", "image_based"):
            text_known.append(int(metrics["text_chars"]))

    failure_rate = (failed_count / selected_count) if selected_count > 0 else 0.0
    coverage_ratio = (
        round(selected_count / candidate_total, 4) if candidate_total > 0 else 0.0
    )

    # Chunk-derived per-file averages over files with known text.
    k = int(chunk_trial.get("sampled_file_count") or 0)
    total_chunks = chunk_trial.get("total_chunks")
    token_est_obj = chunk_trial.get("token_estimate")
    avg_chunks = avg_tokens = avg_tokens_low = avg_tokens_high = None
    if k > 0 and total_chunks is not None and token_est_obj is not None:
        avg_chunks = total_chunks / k
        avg_tokens = token_est_obj["total_tokens_estimate"] / k
        avg_tokens_low = token_est_obj["total_tokens_lower"] / k
        avg_tokens_high = token_est_obj["total_tokens_upper"] / k

    avg_bytes = (selected_bytes / selected_count) if selected_count else 0.0
    avg_text_chars = (sum(text_known) / len(text_known)) if text_known else None
    avg_pages = (sum(pages_known) / len(pages_known)) if pages_known else None

    # Widening factor for high failure rates and skewed text lengths.
    widening = 1.0
    if failure_rate > 0:
        widening *= 1.0 + min(failure_rate, 1.0)
    if text_known:
        avg_known = sum(text_known) / len(text_known)
        if avg_known > 0 and max(text_known) > 3.0 * avg_known:
            widening *= 1.25
    widening = max(1.0, min(3.0, round(widening, 4)))

    full_n = cfg.full_file_count
    full_bytes = cfg.full_total_bytes
    pages_min = cfg.full_pages_min
    pages_max = cfg.full_pages_max

    totals: tuple[int, int, int] | None = None
    total_chunks_est: int | None = None
    if (
        full_n is not None
        and full_n > 0
        and avg_tokens_low is not None
        and avg_tokens is not None
        and avg_tokens_high is not None
    ):
        totals = _clamp_totals(
            avg_tokens_low * full_n,
            avg_tokens * full_n,
            avg_tokens_high * full_n * widening,
        )
        if avg_chunks is not None:
            total_chunks_est = int(round(avg_chunks * full_n))

    parameters: list[tuple[str, float, str]] = []

    def add(name: str, value: float, unit: str) -> None:
        if len(parameters) < MAX_PARAMETERS:
            parameters.append((name, _r4(value), unit))

    if k > 0:
        add("sampled_text_file_count", k, "files")
    if total_chunks is not None:
        add("sampled_total_chunks", total_chunks, "chunks")
    if token_est_obj is not None:
        add("sampled_total_tokens_estimate", token_est_obj["total_tokens_estimate"], "tokens")
    if avg_chunks is not None:
        add("avg_chunks_per_file", avg_chunks, "chunks")
    if avg_tokens is not None and avg_tokens_low is not None and avg_tokens_high is not None:
        add("avg_tokens_per_file", avg_tokens, "tokens")
        add("avg_tokens_lower_per_file", avg_tokens_low, "tokens")
        add("avg_tokens_upper_per_file", avg_tokens_high, "tokens")
    add("avg_bytes_per_file", avg_bytes, "bytes")
    if avg_text_chars is not None:
        add("avg_text_chars_per_file", avg_text_chars, "chars")
    if avg_pages is not None:
        add("avg_pages_per_file", avg_pages, "pages")
    add("failure_rate", failure_rate, "ratio")
    add("widening_factor", widening, "ratio")
    if full_n is not None:
        add("full_file_count", full_n, "files")
    if full_bytes is not None:
        add("full_total_bytes", full_bytes, "bytes")
    if pages_min is not None:
        add("full_pages_min", pages_min, "pages")
    if pages_max is not None:
        add("full_pages_max", pages_max, "pages")
    if totals is not None:
        add("estimated_total_tokens_lower", totals[0], "tokens")
        add("estimated_total_tokens_estimate", totals[1], "tokens")
        add("estimated_total_tokens_upper", totals[2], "tokens")
    if total_chunks_est is not None:
        add("estimated_total_chunks", total_chunks_est, "chunks")

    if totals is not None:
        expression = (
            "estimated_total_tokens_estimate = avg_tokens_per_file * full_file_count; "
            "estimated_total_chunks = avg_chunks_per_file * full_file_count; "
            "upper widened by widening_factor"
        )
    elif avg_tokens is not None:
        expression = (
            "sample_only: avg_tokens_per_file = sampled_total_tokens_estimate / "
            "sampled_text_file_count; full-corpus totals unknown (full_file_count not provided)"
        )
    else:
        expression = (
            "sample token/chunk statistics unknown (no usable text); "
            "full-corpus totals unknown"
        )
    expression = expression[:300]

    # ---- assumptions ------------------------------------------------------
    assumptions.append(
        "Full-corpus scale values (file count, bytes, pages) are enterprise-provided and not independently verified."
    )
    assumptions.append(
        "The sample is assumed representative of the full corpus in format, language and length mix."
    )
    assumptions.append(
        "Trial chunking uses fixed parameters across the sample; chunk counts assume the same extraction behavior across the full corpus."
    )
    assumptions.append(
        "Token counts use a characters-per-token heuristic (Chinese 1.5, English 4.0, other 3.0), not a real tokenizer."
    )
    assumptions.append(
        "Chunk trial measures chunk counts and token estimates only; no retrieval quality is claimed."
    )
    if unknown_text_files:
        assumptions.append(
            "Scanned/image-only files have unknown text without OCR; totals may undercount them."
        )
    if page_sampled_files:
        assumptions.append(
            "Page-sampled documents contribute sampled-page statistics only; whole-document values are inferred."
        )
    if full_bytes is not None:
        assumptions.append(
            "Total bytes are used only to gauge scale; document packing and binary overhead are not modeled."
        )
    if failed_count:
        assumptions.append(
            "Failed files contribute no content estimate; the failure rate is applied only as interval widening."
        )
    if skipped_count:
        assumptions.append(
            "Unsupported or legacy formats contribute no content estimate and may be missing from totals."
        )
    if pages_min is not None and pages_max is not None:
        assumptions.append(
            "The full-corpus page range is an enterprise estimate used only for context, not for token extrapolation."
        )
    assumptions.append(
        "Acceptance of this profile means accepting these assumptions and confidence level."
    )
    # Deduplicate while preserving order and cap at 20.
    assumptions = list(dict.fromkeys(assumptions))[:20]

    # ---- confidence -------------------------------------------------------
    forced_low = (
        selected_count == 0
        or len(succeeded) == 0
        or representativeness in ("temporary_sample", "unknown")
        or failed_count > len(succeeded)
        or failure_rate > 0.5
        or k == 0
        or full_n is None
        or full_n == 0
        or selected_count < 3
    )
    chunk_measured = chunk_trial.get("basis") == "measured"
    high_ok = (
        not forced_low
        and selected_count >= 5
        and failure_rate <= 0.1
        and chunk_measured
        and representativeness == "covers_main_types"
        and (strategy == "full" or coverage_ratio >= 0.25)
    )
    if forced_low:
        confidence = "low"
    elif high_ok:
        confidence = "high"
    else:
        confidence = "medium"

    # ---- limitations ------------------------------------------------------
    if full_n is None:
        limitations.append(
            {
                "code": "full_scale_not_provided",
                "message": "full_file_count was not provided, so full-corpus token and chunk totals are unknown.",
            }
        )
    if selected_count and selected_count < 5:
        limitations.append(
            {
                "code": "small_sample",
                "message": "Fewer than 5 files were sampled; the token interval is widened and confidence cannot be high.",
            }
        )
    if failure_rate > 0.2:
        limitations.append(
            {
                "code": "high_failure_rate",
                "message": "More than 20% of selected files failed; the token interval was widened and confidence was reduced.",
            }
        )
    if skipped_count:
        limitations.append(
            {
                "code": "unsupported_or_legacy_skipped",
                "message": "Some selected files were skipped (unsupported/legacy format or too large); they contribute no content estimate.",
            }
        )
    if unknown_text_files:
        limitations.append(
            {
                "code": "scanned_text_unknown",
                "message": "Scanned/image-only files have unknown text, chunks and tokens without OCR.",
            }
        )
    if page_sampled_files:
        limitations.append(
            {
                "code": "page_sampled_documents",
                "message": "Long documents were sampled by pages; text, chunk and token values are inferred, not exact whole-document measurements.",
            }
        )
    if representativeness == "partial_types":
        limitations.append(
            {
                "code": "partial_types_sample",
                "message": "The sample covers only part of the organization's document types.",
            }
        )
    elif representativeness == "temporary_sample":
        limitations.append(
            {
                "code": "temporary_sample",
                "message": "The sample is a temporary sample; totals are indicative only.",
            }
        )
    elif representativeness == "unknown":
        limitations.append(
            {
                "code": "unknown_representativeness",
                "message": "The representativeness of the sample is unknown; totals are indicative only.",
            }
        )
    if len(succeeded) and not chunk_measured and k > 0:
        limitations.append(
            {
                "code": "chunk_trial_inferred",
                "message": "Chunk statistics are inferred (page-sampled, truncated or partially scanned documents) rather than measured over full documents.",
            }
        )
    if totals is None and avg_tokens is not None:
        limitations.append(
            {
                "code": "full_totals_unknown",
                "message": "Full-corpus token and chunk totals could not be estimated; only sample statistics are reported.",
            }
        )
    if totals is None and avg_tokens is None:
        limitations.append(
            {
                "code": "content_unknown",
                "message": "No usable text was measured in the sample, so chunk and token statistics are unknown.",
            }
        )
    limitations.append(
        {
            "code": "no_retrieval_quality_claim",
            "message": "Chunk trial statistics do not represent retrieval quality.",
        }
    )
    limitations.append(
        {
            "code": "token_estimate_heuristic",
            "message": "Token counts are a heuristic characters-per-token interval, not a tokenizer measurement.",
        }
    )
    # Dedupe by code and cap at 50.
    seen_codes: set[str] = set()
    unique_limits: list[dict[str, str]] = []
    for item in limitations:
        if item["code"] not in seen_codes:
            seen_codes.add(item["code"])
            unique_limits.append(item)
    limitations = unique_limits[:50]

    extrapolation = {
        "formula_id": FORMULA_ID,
        "formula_version": FORMULA_VERSION,
        "expression": expression,
        "parameters": [
            {"name": name, "value": value, "unit": unit}
            for name, value, unit in parameters[:MAX_PARAMETERS]
        ],
        "assumptions": assumptions,
        "coverage": {
            "candidate_files": candidate_total,
            "sampled_files": selected_count,
            "coverage_ratio": coverage_ratio,
        },
        "confidence": confidence,
    }
    return extrapolation, limitations, warnings, confidence
