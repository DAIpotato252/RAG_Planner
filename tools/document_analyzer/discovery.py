"""Read-only discovery and deterministic stratified sampling.

Discovery never writes, never follows symlinks / junctions / mount points,
never leaves the selected directory, and bounds the number of entries read.
Only extension-level format detection is done for directory candidates;
selected files are read (and magic-verified) later by the extractor.
"""

from __future__ import annotations

import os
import stat
import zlib
from dataclasses import dataclass, field
from typing import Any

from .config import AnalyzerConfig
from .detection import Detection, detect_format, extension_label, read_head
from .safety import is_link_or_junction, is_mount_point

SIZE_BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("small", 0, 64 * 1024),
    ("medium", 64 * 1024, 1 * 1024 * 1024),
    ("large", 1 * 1024 * 1024, 16 * 1024 * 1024),
    ("xlarge", 16 * 1024 * 1024, None),
)
FORMAT_LABELS = {
    "pdf": "pdf",
    "word": "word",
    "ppt": "ppt",
    "excel": "excel",
    "txt_markdown": "text",
    "html": "html",
    "image_scan": "image",
    "email": "email",
    "other": "other",
    "unknown": "unknown",
}
EXCLUDED_NAMES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
SUPPORTED_SELECTION_FORMATS = frozenset(
    {"pdf", "word", "ppt", "excel", "txt_markdown", "html", "image_scan"}
)


@dataclass
class Candidate:
    path: str
    extension: str
    detected_format: str
    legacy: bool
    encrypted_or_ole: bool
    size_bytes: int
    metadata_error: str | None = None
    stratum_id: str = ""
    stratum_label: str = ""


@dataclass
class Discovered:
    candidates: list[Candidate]
    entries_examined: int
    discovered_files: int
    excluded_files: int
    links_skipped: int
    directories_scanned: int
    depth_limited: int
    scan_limit_reached: bool
    warnings: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class SamplingOutcome:
    selected: list[Candidate]
    strata: list[dict[str, Any]]
    stratification_keys: list[str]
    candidate_total: int
    sampled_total: int
    not_sampled_total: int
    not_sampled_reasons: list[str]
    selection_method: str
    warnings: list[tuple[str, str]] = field(default_factory=list)


def size_bucket(size: int) -> str:
    for name, low, high in SIZE_BUCKETS:
        if size >= low and (high is None or size < high):
            return name
    return "xlarge"


def stratum_for(detected_format: str, size: int) -> tuple[str, str]:
    fmt = detected_format if detected_format in FORMAT_LABELS else "unknown"
    bucket = size_bucket(size)
    name = FORMAT_LABELS[fmt]
    return f"{fmt}__{bucket}", f"{name} {bucket}"


def _assign_stratum(candidate: Candidate) -> None:
    if candidate.metadata_error:
        candidate.stratum_id = "unreadable__unknown"
        candidate.stratum_label = "unreadable unknown"
    else:
        candidate.stratum_id, candidate.stratum_label = stratum_for(
            candidate.detected_format, candidate.size_bytes
        )


def _excluded_by_rule(name: str) -> bool:
    lowered = name.lower()
    if lowered in EXCLUDED_NAMES:
        return True
    # Office lock files, temp files and editor swap files.
    if name.startswith("~$") or name.endswith((".tmp", ".swp", ".part", ".crdownload")):
        return True
    return False


def _input_candidate(path: str) -> Candidate | None:
    name = os.path.basename(path)
    extension = extension_label(name)
    try:
        info = os.lstat(path)
    except OSError:
        return Candidate(
            path=path,
            extension=extension,
            detected_format="other",
            legacy=False,
            encrypted_or_ole=False,
            size_bytes=0,
            metadata_error="unreadable",
        )
    if is_link_or_junction(path) or not stat.S_ISREG(info.st_mode):
        return Candidate(
            path=path,
            extension=extension,
            detected_format="other",
            legacy=False,
            encrypted_or_ole=False,
            size_bytes=0,
            metadata_error="unreadable",
        )
    try:
        head = read_head(path) if info.st_size > 0 else b""
    except OSError:
        head = b""
    detection: Detection = detect_format(extension, head)
    return Candidate(
        path=path,
        extension=extension,
        detected_format=detection.detected_format,
        legacy=detection.legacy,
        encrypted_or_ole=detection.encrypted_or_ole,
        size_bytes=max(0, int(info.st_size)),
    )


def discover_files(cfg: AnalyzerConfig) -> Discovered:
    """Discover candidate files from ``--input`` files."""
    candidates: list[Candidate] = []
    for path in cfg.inputs:
        candidate = _input_candidate(str(path))
        if candidate is not None:
            _assign_stratum(candidate)
            candidates.append(candidate)
    return Discovered(
        candidates=candidates,
        entries_examined=len(candidates),
        discovered_files=len(candidates),
        excluded_files=0,
        links_skipped=0,
        directories_scanned=0,
        depth_limited=0,
        scan_limit_reached=False,
    )


def discover_directory(cfg: AnalyzerConfig) -> Discovered:
    """Walk ``--directory`` read-only, bounded by entry count and depth."""
    root = str(cfg.directory)
    candidates: list[Candidate] = []
    entries_examined = 0
    excluded_files = 0
    links_skipped = 0
    directories_scanned = 1
    depth_limited = 0
    scan_limit_reached = False
    warnings: list[tuple[str, str]] = []
    max_entries = cfg.max_scan_entries
    max_depth = cfg.max_depth

    def handle_file(full_path: str, name: str) -> None:
        nonlocal excluded_files
        if _excluded_by_rule(name):
            excluded_files += 1
            return
        extension = extension_label(name)
        detection = detect_format(extension, b"")
        try:
            info = os.lstat(full_path)
        except PermissionError:
            candidates.append(
                Candidate(
                    path=full_path,
                    extension=extension,
                    detected_format="other",
                    legacy=False,
                    encrypted_or_ole=False,
                    size_bytes=0,
                    metadata_error="permission_denied",
                )
            )
            _assign_stratum(candidates[-1])
            return
        except OSError:
            candidates.append(
                Candidate(
                    path=full_path,
                    extension=extension,
                    detected_format="other",
                    legacy=False,
                    encrypted_or_ole=False,
                    size_bytes=0,
                    metadata_error="unreadable",
                )
            )
            _assign_stratum(candidates[-1])
            return
        candidate = Candidate(
            path=full_path,
            extension=extension,
            detected_format=detection.detected_format,
            legacy=detection.legacy,
            encrypted_or_ole=False,
            size_bytes=max(0, int(info.st_size)),
        )
        _assign_stratum(candidate)
        candidates.append(candidate)

    def walk(directory: str, depth: int) -> None:
        nonlocal entries_examined, links_skipped, directories_scanned, depth_limited, scan_limit_reached
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.lower())
        except PermissionError:
            warnings.append(
                ("directory_permission_denied", "A subdirectory could not be listed and was skipped.")
            )
            return
        except OSError:
            warnings.append(("directory_unreadable", "A subdirectory could not be listed and was skipped."))
            return
        for entry in entries:
            if entries_examined >= max_entries:
                scan_limit_reached = True
                return
            entries_examined += 1
            full_path = os.path.join(directory, entry.name)
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
                is_link = entry.is_symlink()
            except OSError:
                continue
            if is_link or is_link_or_junction(full_path):
                links_skipped += 1
                continue
            if is_dir:
                if depth >= max_depth:
                    depth_limited += 1
                    continue
                if is_mount_point(full_path):
                    links_skipped += 1
                    continue
                directories_scanned += 1
                walk(full_path, depth + 1)
                if scan_limit_reached:
                    return
            elif is_file:
                handle_file(full_path, entry.name)
            else:
                # Special files (sockets, devices, ...) are never opened.
                links_skipped += 1

    walk(root, 0)

    if scan_limit_reached:
        warnings.append(
            (
                "scan_entry_limit_reached",
                "The directory walk stopped at max_scan_entries; the candidate population is therefore partial.",
            )
        )
    if links_skipped:
        warnings.append(
            (
                "links_skipped",
                "Symbolic links, junctions, mount points or special files were skipped and never followed.",
            )
        )
    if depth_limited:
        warnings.append(
            (
                "directory_depth_limit_reached",
                "Subdirectories deeper than max_depth were not scanned.",
            )
        )
    if excluded_files:
        warnings.append(
            (
                "excluded_rule_files",
                "Hidden/system/temporary files (for example Office lock files) were excluded by rule.",
            )
        )
    return Discovered(
        candidates=candidates,
        entries_examined=entries_examined,
        discovered_files=len(candidates),
        excluded_files=excluded_files,
        links_skipped=links_skipped,
        directories_scanned=directories_scanned,
        depth_limited=depth_limited,
        scan_limit_reached=scan_limit_reached,
        warnings=warnings,
    )


def discover(cfg: AnalyzerConfig) -> Discovered:
    if cfg.source_mode == "directory":
        return discover_directory(cfg)
    return discover_files(cfg)


def derive_label_seed(base_seed: int, label: str) -> int:
    crc = zlib.crc32(label.encode("utf-8")) & 0x7FFFFFFF
    mixed = (base_seed * 2654435761 + crc * 40503 + 97) & 0x7FFFFFFF
    return mixed


def _is_eligible(candidate: Candidate, cfg: AnalyzerConfig) -> bool:
    if candidate.metadata_error:
        return True
    if candidate.legacy or candidate.detected_format not in SUPPORTED_SELECTION_FORMATS:
        return False
    if candidate.size_bytes > cfg.max_file_size_bytes:
        return False
    return True


def _ineligible_reason(candidate: Candidate, cfg: AnalyzerConfig) -> str:
    if candidate.size_bytes > cfg.max_file_size_bytes:
        return "file_too_large"
    return "unsupported_format"


def sample_population(discovered: Discovered, cfg: AnalyzerConfig) -> SamplingOutcome:
    """Deterministic, seeded stratified sampling over the candidate population."""
    import random

    candidates = list(discovered.candidates)
    if not candidates:
        return SamplingOutcome(
            selected=[],
            strata=[],
            stratification_keys=["detected_format", "size_bucket"],
            candidate_total=0,
            sampled_total=0,
            not_sampled_total=0,
            not_sampled_reasons=[],
            selection_method=(
                "full_small_directory"
                if cfg.source_mode == "directory" and cfg.strategy == "full"
                else "enterprise_selected"
                if cfg.strategy == "full"
                else "stratified_sampling"
            ),
        )

    by_stratum: dict[str, list[Candidate]] = {}
    labels: dict[str, str] = {}
    for candidate in candidates:
        by_stratum.setdefault(candidate.stratum_id, []).append(candidate)
        labels[candidate.stratum_id] = candidate.stratum_label
    stratum_ids = sorted(by_stratum)
    for sid in stratum_ids:
        by_stratum[sid].sort(key=lambda c: os.path.normcase(c.path))

    eligible_by_stratum = {
        sid: [c for c in by_stratum[sid] if _is_eligible(c, cfg)] for sid in stratum_ids
    }
    eligible_total = sum(len(v) for v in eligible_by_stratum.values())
    quota = min(cfg.max_selected_files, eligible_total)
    selected: list[Candidate] = []
    remaining_bytes = cfg.max_total_bytes
    bytes_limited = False
    quota_limited = False

    def take(sid: str, count: int) -> int:
        nonlocal remaining_bytes, bytes_limited
        pool = list(eligible_by_stratum[sid])
        rng = random.Random(derive_label_seed(cfg.seed, sid))
        rng.shuffle(pool)
        taken = 0
        for candidate in pool:
            if taken >= count:
                break
            if candidate.size_bytes > remaining_bytes:
                bytes_limited = True
                continue
            selected.append(candidate)
            remaining_bytes -= candidate.size_bytes
            taken += 1
        return taken

    if cfg.strategy == "full":
        if eligible_total > quota:
            quota_limited = True
        # Deterministic order over strata, shuffled inside each stratum.
        budget_left = quota
        for sid in stratum_ids:
            need = min(len(eligible_by_stratum[sid]), budget_left)
            got = take(sid, need)
            budget_left -= got
            if budget_left <= 0:
                break
    else:
        eligible_strata = [sid for sid in stratum_ids if eligible_by_stratum[sid]]
        allocation = {sid: 0 for sid in stratum_ids}
        if quota > 0 and eligible_strata:
            # Guarantee one candidate per eligible stratum when the quota allows.
            ordered = sorted(
                eligible_strata, key=lambda s: (-len(eligible_by_stratum[s]), s)
            )
            remaining_quota = quota
            for sid in ordered:
                if remaining_quota <= 0:
                    break
                allocation[sid] = 1
                remaining_quota -= 1
            if remaining_quota > 0:
                total_eligible = sum(len(eligible_by_stratum[s]) for s in eligible_strata)
                remainders: list[tuple[float, str]] = []
                for sid in eligible_strata:
                    n = len(eligible_by_stratum[sid])
                    exact = remaining_quota * n / total_eligible
                    extra = int(exact)
                    allocation[sid] += extra
                    remainders.append((exact - extra, sid))
                assigned = sum(allocation[sid] for sid in eligible_strata)
                leftover = quota - assigned
                remainders.sort(key=lambda item: (-item[0], item[1]))
                for _, sid in remainders:
                    if leftover <= 0:
                        break
                    if allocation[sid] < len(eligible_by_stratum[sid]):
                        allocation[sid] += 1
                        leftover -= 1
            for sid in stratum_ids:
                if allocation[sid] > 0:
                    take(sid, allocation[sid])
        if eligible_total > quota:
            quota_limited = True

    selected_ids = {id(c) for c in selected}
    strata_out: list[dict[str, Any]] = []
    for sid in stratum_ids:
        members = by_stratum[sid]
        sampled = sum(1 for c in members if id(c) in selected_ids)
        not_sampled = len(members) - sampled
        reason: str | None = None
        if not_sampled > 0:
            eligible_members = eligible_by_stratum[sid]
            if not eligible_members:
                reason = _ineligible_reason(members[0], cfg)
            elif sampled < len(eligible_members):
                ineligible_present = len(members) > len(eligible_members)
                if sampled == 0 and cfg.strategy == "stratified":
                    reason = "stratum_budget"
                elif bytes_limited:
                    reason = "quota_reached"
                elif quota_limited and sampled >= len(eligible_members):
                    reason = (
                        "quota_reached"
                    )  # only ineligible files remain unselected
                elif cfg.strategy == "full":
                    reason = "quota_reached"
                elif ineligible_present and sampled >= len(eligible_members):
                    reason = _ineligible_reason(
                        next(c for c in members if not _is_eligible(c, cfg)), cfg
                    )
                else:
                    reason = (
                        "random_not_selected"
                        if cfg.strategy == "stratified"
                        else "quota_reached"
                    )
            else:
                # every eligible member was sampled; unselected ones are ineligible
                reason = _ineligible_reason(
                    next(c for c in members if not _is_eligible(c, cfg)), cfg
                )
        strata_out.append(
            {
                "stratum_id": sid,
                "stratum_label": labels[sid],
                "candidate_count": len(members),
                "sampled_count": sampled,
                "not_sampled_count": not_sampled,
                "not_sampled_reason": reason,
            }
        )

    selected.sort(key=lambda c: (c.stratum_id, os.path.normcase(c.path)))
    reasons = sorted(
        {item["not_sampled_reason"] for item in strata_out if item["not_sampled_reason"] is not None}
    )
    if cfg.source_mode == "files":
        selection_method = (
            "enterprise_selected" if cfg.strategy == "full" else "stratified_sampling"
        )
    else:
        if cfg.strategy == "full" and quota >= eligible_total and not bytes_limited:
            selection_method = "full_small_directory"
        else:
            selection_method = "stratified_sampling"
    warnings: list[tuple[str, str]] = []
    if bytes_limited:
        warnings.append(
            (
                "max_total_bytes_reached",
                "The selected sample stopped adding files once max_total_bytes was reached.",
            )
        )
    if quota_limited:
        warnings.append(
            (
                "max_selected_files_reached",
                "The selected sample is capped by max_selected_files.",
            )
        )
    return SamplingOutcome(
        selected=selected,
        strata=strata_out,
        stratification_keys=["detected_format", "size_bucket"],
        candidate_total=len(candidates),
        sampled_total=len(selected),
        not_sampled_total=len(candidates) - len(selected),
        not_sampled_reasons=reasons,
        selection_method=selection_method,
        warnings=warnings,
    )
