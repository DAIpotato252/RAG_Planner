"""Deterministic, reproducible trial chunking and chunk statistics.

Chunk parameters are a fixed, documented combination (no retrieval-quality
claim).  Strategies are deterministic pure string transforms.
"""

from __future__ import annotations

import re
from typing import Any

from .config import AnalyzerConfig
from .metrics import (
    ParsedDocument,
    build_chunk_length_stats,
    build_token_estimate,
    estimate_tokens,
)

_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n+")
_HEADING_SPLIT = re.compile(r"(?=\n#{1,6}\s)|(?=\n={3,}\n)|(?=\n-{3,}\n)")


def _fixed_windows(text: str, target: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    length = len(text)
    if length == 0:
        return chunks
    stride = max(1, target - overlap)
    start = 0
    while start < length:
        piece = text[start : start + target]
        if piece.strip():
            chunks.append(piece.strip())
        if start + target >= length:
            break
        start += stride
    return chunks


def _merge_units(units: list[str], target: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for unit in units:
        if not unit.strip():
            continue
        if len(unit) > target:
            if current:
                chunks.append(current.strip())
                current = ""
            chunks.extend(_fixed_windows(unit, target, overlap))
            continue
        candidate = unit if not current else current + "\n" + unit
        if len(candidate) <= target:
            current = candidate
        else:
            if current:
                chunks.append(current.strip())
            current = unit
    if current.strip():
        chunks.append(current.strip())
    return chunks


def chunk_text(
    text: str, *, strategy: str, target_chars: int, overlap_chars: int
) -> list[str]:
    if not text:
        return []
    if strategy in ("fixed_chars", "recursive_chars"):
        return _fixed_windows(text, target_chars, overlap_chars)
    if strategy == "paragraph":
        units = [part.strip() for part in _PARAGRAPH_SPLIT.split(text)]
        return _merge_units(units, target_chars, overlap_chars)
    if strategy == "structure_aware":
        units = [part.strip() for part in _HEADING_SPLIT.split(text)]
        merged: list[str] = []
        for unit in units:
            if not unit.strip():
                continue
            merged.extend(unit.split("\n\n"))
        return _merge_units(merged, target_chars, overlap_chars)
    return _fixed_windows(text, target_chars, overlap_chars)


def run_chunk_trial(
    docs: list[ParsedDocument],
    cfg: AnalyzerConfig,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Measure chunk statistics over parsed documents with known text.

    Scanned/image-only documents (text unknown without OCR) are excluded from
    the chunk statistics and force ``basis = inferred`` so the result is never
    presented as an exact whole-sample measurement.
    """
    parameters = {
        "strategy": cfg.chunk_strategy,
        "target_chars": cfg.chunk_target_chars,
        "overlap_chars": cfg.chunk_overlap_chars,
    }
    warnings: list[tuple[str, str]] = []
    known_text_docs: list[ParsedDocument] = []
    unknown_text_files = 0
    for doc in docs:
        is_scan = doc.scan_classification in ("scanned", "image_based")
        if is_scan and not doc.text.strip():
            unknown_text_files += 1
            continue
        known_text_docs.append(doc)

    if not known_text_docs:
        if unknown_text_files:
            warnings.append(
                (
                    "chunk_trial_unknown_for_scanned_files",
                    "Scanned/image-only files have unknown text without OCR; the chunk trial is unknown.",
                )
            )
        return (
            {
                "basis": "unknown",
                "parameters": parameters,
                "sampled_file_count": 0,
                "total_chunks": None,
                "chunks_per_file_mean": None,
                "length_chars": None,
                "token_estimate": None,
            },
            warnings,
        )

    all_lengths: list[int] = []
    token_lower = token_estimate = token_upper = 0
    inferred = False
    for doc in known_text_docs:
        if doc.sampled_pages or doc.text_truncated:
            inferred = True
        if doc.scan_classification in ("scanned", "image_based", "mixed"):
            inferred = True
        chunks = chunk_text(
            doc.text,
            strategy=cfg.chunk_strategy,
            target_chars=cfg.chunk_target_chars,
            overlap_chars=cfg.chunk_overlap_chars,
        )
        for chunk in chunks:
            all_lengths.append(len(chunk))
            lower, est, upper = estimate_tokens(chunk)
            token_lower += lower
            token_estimate += est
            token_upper += upper

    total_chunks = len(all_lengths)
    sampled_file_count = len(known_text_docs)
    mean_chunks = round(total_chunks / sampled_file_count, 4)
    if unknown_text_files:
        inferred = True
        warnings.append(
            (
                "chunk_trial_excludes_unknown_text",
                "Scanned/image-only files without text were excluded from the chunk trial; totals cover known text only.",
            )
        )
    if any(doc.sampled_pages for doc in known_text_docs):
        warnings.append(
            (
                "chunk_trial_page_sampled",
                "At least one document was sampled by pages; chunk counts are inferred from sampled pages, not exact whole-document counts.",
            )
        )
    if any(doc.text_truncated for doc in known_text_docs):
        warnings.append(
            (
                "chunk_trial_text_truncated",
                "At least one document's extracted text was truncated at the per-file cap.",
            )
        )

    basis = "inferred" if inferred else "measured"
    if total_chunks == 0:
        token_estimate_obj = build_token_estimate(0, 0, 0)
        length_stats = None
    else:
        token_estimate_obj = build_token_estimate(token_lower, token_estimate, token_upper)
        length_stats = build_chunk_length_stats(all_lengths)
    return (
        {
            "basis": basis,
            "parameters": parameters,
            "sampled_file_count": sampled_file_count,
            "total_chunks": total_chunks,
            "chunks_per_file_mean": mean_chunks,
            "length_chars": length_stats,
            "token_estimate": token_estimate_obj,
        },
        warnings,
    )
