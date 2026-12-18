"""Per-document parsed representation, metrics and bounded text statistics."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .safety import TimeoutGuard, round4

#: Fixed, documented heuristic token parameters (not a real tokenizer).
CHINESE_CHARS_PER_TOKEN = 1.5
ENGLISH_CHARS_PER_TOKEN = 4.0
OTHER_CHARS_PER_TOKEN = 3.0
TOKEN_INTERVAL_LOW_FACTOR = 0.75
TOKEN_INTERVAL_HIGH_FACTOR = 1.25

#: Upper bound on extracted text per file (keeps parsing bounded).
MAX_EXTRACTED_CHARS = 2_000_000

SCAN_CLASSIFICATIONS = ("text_based", "scanned", "image_based", "mixed")
STATIC_FORMATS = ("txt_markdown", "html", "image_scan", "unknown")


@dataclass
class ParsedDocument:
    """Format-neutral result produced by any parser (text is in memory only)."""

    detected_format: str
    text: str = ""
    page_count: int | None = None
    page_count_basis: str = "unknown"
    sheet_count: int | None = None
    slide_count: int | None = None
    table_count: int | None = None
    image_count: int | None = None
    scan_classification: str | None = None
    scan_basis: str = "inferred"
    has_complex_layout: bool | None = None
    page_sample: dict[str, Any] | None = None
    text_truncated: bool = False
    text_chars_measured: bool = True
    sampled_pages: bool = False
    warnings: list[tuple[str, str]] = field(default_factory=list)


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
    )


def count_scripts(text: str) -> tuple[int, int, int]:
    """Return counts of Chinese, English (ASCII letters) and other letters."""
    chinese = english = other = 0
    for char in text:
        if _is_cjk(char):
            chinese += 1
        elif "a" <= char <= "z" or "A" <= char <= "Z":
            english += 1
        elif char.isalpha():
            other += 1
    return chinese, english, other


def language_percentages(text: str) -> tuple[float, float, float] | None:
    """Language family percentages (sum exactly 100) or None when no letters."""
    chinese, english, other = count_scripts(text)
    total = chinese + english + other
    if total == 0:
        return None
    zh = round(chinese * 100.0 / total, 2)
    en = round(english * 100.0 / total, 2)
    oth = round(100.0 - zh - en, 2)
    if oth < 0:
        en = round(max(0.0, en - 0.01), 2)
        oth = round(100.0 - zh - en, 2)
    return zh, en, oth


def estimate_tokens(text: str) -> tuple[int, int, int]:
    """Heuristic token interval (lower, estimate, upper) for a text."""
    chinese, english, other = count_scripts(text)
    estimate = chinese / CHINESE_CHARS_PER_TOKEN + english / ENGLISH_CHARS_PER_TOKEN + other / OTHER_CHARS_PER_TOKEN
    est = int(round(estimate))
    lower = min(est, int(math.floor(est * TOKEN_INTERVAL_LOW_FACTOR)))
    upper = max(est, int(math.ceil(est * TOKEN_INTERVAL_HIGH_FACTOR)))
    return lower, est, upper


def _basis_pair(value: Any, basis: str = "unknown") -> tuple[str, Any]:
    if basis == "unknown" or value is None:
        return "unknown", None
    return basis, value


def build_metrics(doc: ParsedDocument) -> dict[str, Any]:
    """Build the contract ``FileMetrics`` object with explicit bases."""
    metrics: dict[str, Any] = {}
    basis_fields = {
        "text_density_chars_per_page": "text_density_basis",
        "language_ratio": "language_basis",
        "scan_classification": "scan_basis",
        "has_complex_layout": "complex_layout_basis",
    }

    def put(name: str, value: Any, basis: str) -> None:
        b, v = _basis_pair(value, basis)
        metrics[basis_fields.get(name, f"{name}_basis")] = b
        metrics[name] = v

    partial_text = bool(doc.sampled_pages or doc.text_truncated or not doc.text_chars_measured)
    text_basis = "inferred" if partial_text else "measured"

    # Pages / sheets / slides.
    put("page_count", doc.page_count, doc.page_count_basis if doc.page_count is not None else "unknown")
    put("sheet_count", doc.sheet_count, "measured" if doc.sheet_count is not None else "unknown")
    put("slide_count", doc.slide_count, "measured" if doc.slide_count is not None else "unknown")

    # Text-layer metrics.  Scanned/image-based documents have no trustworthy
    # text layer; without OCR their text, language and density stay unknown.
    scan = doc.scan_classification if doc.scan_classification in SCAN_CLASSIFICATIONS else None
    no_text_layer = scan in ("scanned", "image_based")
    if no_text_layer:
        put("text_chars", None, "unknown")
        put("language_ratio", None, "unknown")
        put("text_density_chars_per_page", None, "unknown")
        text_chars_value = None
    else:
        text_chars_value = len(doc.text)
        basis = text_basis
        put("text_chars", text_chars_value, basis)
        ratio = language_percentages(doc.text)
        if ratio is None:
            put("language_ratio", None, "unknown")
        else:
            zh, en, oth = ratio
            put(
                "language_ratio",
                {"chinese_percent": zh, "english_percent": en, "other_percent": oth},
                basis,
            )
        if doc.page_count is not None and doc.page_count > 0:
            density = round(text_chars_value / doc.page_count, 4)
            put("text_density_chars_per_page", density, text_basis)
        else:
            put("text_density_chars_per_page", None, "unknown")

    # Scan classification.
    if scan is None:
        put("scan_classification", None, "unknown")
    else:
        put("scan_classification", scan, doc.scan_basis)

    # Tables, images and a coarse complex-layout flag.
    put("table_count", doc.table_count, "measured" if doc.table_count is not None else "unknown")
    put("image_count", doc.image_count, "measured" if doc.image_count is not None else "unknown")
    if doc.has_complex_layout is None:
        put("has_complex_layout", None, "unknown")
    else:
        put("has_complex_layout", bool(doc.has_complex_layout), "inferred")

    return metrics


def build_chunk_length_stats(lengths: list[int]) -> dict[str, float] | None:
    if not lengths:
        return None
    ordered = sorted(lengths)
    n = len(ordered)

    def percentile(p: float) -> int:
        index = max(0, min(n - 1, int(math.ceil(p / 100.0 * n)) - 1))
        return ordered[index]

    mean = sum(ordered) / n
    p50 = percentile(50)
    p90 = percentile(90)
    lo = float(ordered[0])
    hi = float(ordered[-1])
    mean = round4(mean)
    # Rounding may push the mean a hair outside [min, max]; clamp it back.
    mean = max(lo, min(hi, mean))
    return {
        "min_chars": round4(lo),
        "p50_chars": round4(float(p50)),
        "p90_chars": round4(float(p90)),
        "mean_chars": mean,
        "max_chars": round4(hi),
    }


def build_token_estimate(lower: int, estimate: int, upper: int) -> dict[str, Any]:
    lower = max(0, int(lower))
    estimate = max(lower, int(estimate))
    upper = max(estimate, int(upper))
    return {
        "estimator": "heuristic_chars_per_token",
        "chinese_chars_per_token": CHINESE_CHARS_PER_TOKEN,
        "english_chars_per_token": ENGLISH_CHARS_PER_TOKEN,
        "total_tokens_lower": lower,
        "total_tokens_estimate": estimate,
        "total_tokens_upper": upper,
    }


def check_timeout(guard: TimeoutGuard) -> None:
    guard.check()
