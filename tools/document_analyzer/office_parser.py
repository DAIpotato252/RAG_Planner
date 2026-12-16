"""Safe, bounded OOXML readers for DOCX / PPTX / XLSX using only the stdlib.

Security posture: ZIP entries are validated before any read (entry count,
uncompressed total, compression ratio, encrypted entry, traversal names),
XML is parsed with ElementTree only after rejecting DTD/ENTITY declarations
(no external entities, no external resource loading), and nothing is ever
executed (macros/scripts are detected and reported, never run).  Only the
main document parts plus headers/footers are read.
"""

from __future__ import annotations

import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

from .errors import FileFailure
from .metrics import MAX_EXTRACTED_CHARS, ParsedDocument
from .pagination import select_page_positions
from .safety import TimeoutGuard

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".emf", ".wmf", ".webp", ".svg")
# Scan the whole part, not just a prefix: a DOCTYPE/ENTITY declaration
# anywhere in the buffer must be rejected before ElementTree sees it.
DTD_PATTERN = re.compile(rb"<!(?:doctype|entity)\b", re.IGNORECASE)
MAX_XML_DEPTH = 128


def _local(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _attr(elem: ET.Element, local_name: str) -> str | None:
    for key, value in elem.attrib.items():
        if _local(key) == local_name:
            return value
    return None


class _Package:
    """Validated ZIP container with bounded reads."""

    def __init__(
        self,
        data: bytes,
        *,
        max_entries: int,
        max_uncompressed: int,
        max_ratio: float,
        guard: TimeoutGuard,
    ) -> None:
        self.guard = guard
        self.max_uncompressed = max_uncompressed
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, OSError, ValueError):
            raise FileFailure("corrupt", "ooxml_not_zip") from None
        infos = self.zf.infolist()
        if len(infos) > max_entries:
            raise FileFailure("other", "ooxml_entry_limit_exceeded")
        total = 0
        self.names: list[str] = []
        for info in infos:
            name = info.filename
            if (
                name.startswith("/")
                or "\\" in name
                or ".." in name.split("/")
                or (len(name) > 1 and name[1] == ":")
            ):
                raise FileFailure("corrupt", "ooxml_unsafe_entry_name")
            if info.flag_bits & 0x1:
                raise FileFailure("encrypted", "ooxml_encrypted_entry")
            if info.file_size > max_uncompressed:
                raise FileFailure("other", "ooxml_uncompressed_limit_exceeded")
            if info.file_size > 65_536:
                if info.compress_size <= 0:
                    raise FileFailure("other", "ooxml_compression_ratio_exceeded")
                if info.file_size / info.compress_size > max_ratio:
                    raise FileFailure("other", "ooxml_compression_ratio_exceeded")
            total += info.file_size
            if total > max_uncompressed:
                raise FileFailure("other", "ooxml_uncompressed_limit_exceeded")
            self.names.append(name)
        self.name_set = set(self.names)

    def has(self, name: str) -> bool:
        return name in self.name_set

    def read(self, name: str, limit: int | None = None) -> bytes:
        cap = self.max_uncompressed if limit is None else min(limit, self.max_uncompressed)
        try:
            with self.zf.open(name, "r") as handle:
                data = handle.read(cap + 1)
        except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, ValueError):
            raise FileFailure("corrupt", "ooxml_read_failed") from None
        if len(data) > cap:
            raise FileFailure("other", "ooxml_uncompressed_limit_exceeded")
        return data

    def xml(self, name: str, guard: TimeoutGuard) -> ET.Element:
        guard.check()
        raw = self.read(name)
        # ElementTree accepts UTF-16/UTF-32 encoded XML, where ASCII markup
        # characters are interleaved with NUL bytes.  Scan the NUL-stripped
        # view as well so an encoded DOCTYPE/ENTITY declaration cannot bypass
        # the pre-parse rejection (fail closed).
        if DTD_PATTERN.search(raw) or DTD_PATTERN.search(raw.replace(b"\x00", b"")):
            raise FileFailure("corrupt", "ooxml_dtd_rejected")
        try:
            root = ET.fromstring(raw)
        except (ET.ParseError, ValueError, RecursionError):
            raise FileFailure("corrupt", "ooxml_invalid_xml") from None
        except Exception:
            raise FileFailure("corrupt", "ooxml_invalid_xml") from None
        return root


def _safe_walk(root: ET.Element, guard: TimeoutGuard, on_text, on_tag=None) -> None:
    """Iterative depth-bounded DFS over XML elements."""
    stack: list[tuple[ET.Element, int, bool]] = [(root, 0, False)]
    steps = 0
    while stack:
        elem, depth, exiting = stack.pop()
        steps += 1
        if steps % 2048 == 0:
            guard.check()
        if exiting:
            if on_tag is not None:
                on_tag(_local(elem.tag), True, elem)
            continue
        if depth > MAX_XML_DEPTH:
            raise FileFailure("corrupt", "ooxml_xml_too_deep")
        tag = _local(elem.tag)
        if on_tag is not None:
            on_tag(tag, False, elem)
        children = list(elem)
        stack.append((elem, depth, True))
        for child in reversed(children):
            stack.append((child, depth + 1, False))
        text = elem.text
        if tag == "t" and text:
            on_text(text)


def _image_part_count(pkg: _Package) -> int:
    return sum(1 for name in pkg.names if name.lower().endswith(IMAGE_EXTS))


def _has_macro_part(pkg: _Package) -> bool:
    return any(name.lower().endswith("vbaproject.bin") for name in pkg.names)


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
def parse_docx(
    data: bytes, *, max_entries: int, max_uncompressed: int, max_ratio: float, guard: TimeoutGuard
) -> ParsedDocument:
    pkg = _Package(
        data,
        max_entries=max_entries,
        max_uncompressed=max_uncompressed,
        max_ratio=max_ratio,
        guard=guard,
    )
    if not pkg.has("word/document.xml"):
        raise FileFailure("corrupt", "ooxml_missing_part")
    root = pkg.xml("word/document.xml", guard)
    body = None
    for child in root:
        if _local(child.tag) == "body":
            body = child
            break
    if body is None:
        raise FileFailure("corrupt", "ooxml_missing_part")

    pieces: list[str] = []
    counts = {"tables": 0}
    complex_markers = {"textbox": False, "columns": False}

    def on_tag(tag: str, exiting: bool, elem: ET.Element) -> None:
        if exiting:
            if tag == "p":
                pieces.append("\n")
            return
        if tag == "tbl":
            counts["tables"] += 1
        elif tag == "tab":
            pieces.append("\t")
        elif tag in ("br", "cr"):
            pieces.append("\n")
        elif tag == "txbxContent":
            complex_markers["textbox"] = True
        elif tag == "cols":
            try:
                num = int(_attr(elem, "num") or "1")
                if num > 1:
                    complex_markers["columns"] = True
            except ValueError:
                pass

    def on_text(text: str) -> None:
        pieces.append(text)

    _safe_walk(body, guard, on_text, on_tag)

    # Header / footer documents contribute text only.
    for name in sorted(pkg.names):
        if re.fullmatch(r"word/(header|footer)\d*\.xml", name):
            try:
                hf_root = pkg.xml(name, guard)
            except FileFailure:
                continue

            def hf_tag(tag: str, exiting: bool, elem: ET.Element) -> None:
                if exiting and tag == "p":
                    pieces.append("\n")
                elif not exiting and tag == "tab":
                    pieces.append("\t")

            _safe_walk(hf_root, guard, on_text, hf_tag)

    text = "".join(pieces)
    truncated = False
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS]
        truncated = True

    tables = counts["tables"]
    images = _image_part_count(pkg)
    complex_layout = (
        tables >= 2
        or (tables >= 1 and images >= 1)
        or images >= 5
        or complex_markers["textbox"]
        or complex_markers["columns"]
    )
    warnings: list[tuple[str, str]] = []
    if _has_macro_part(pkg):
        warnings.append(("macros_detected_not_executed", "The package contains a VBA macro part; it was not executed."))
    if truncated:
        warnings.append(("text_extraction_truncated", "Extracted text exceeded the per-file character cap and was truncated."))
    return ParsedDocument(
        detected_format="word",
        text=text,
        page_count=None,
        page_count_basis="unknown",
        table_count=tables,
        image_count=images,
        scan_classification="text_based",
        scan_basis="inferred",
        has_complex_layout=complex_layout,
        text_truncated=truncated,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# PPTX
# ---------------------------------------------------------------------------
def parse_pptx(
    data: bytes,
    *,
    max_entries: int,
    max_uncompressed: int,
    max_ratio: float,
    guard: TimeoutGuard,
    seed: int,
    page_sample_threshold: int,
    max_page_samples: int,
) -> ParsedDocument:
    pkg = _Package(
        data,
        max_entries=max_entries,
        max_uncompressed=max_uncompressed,
        max_ratio=max_ratio,
        guard=guard,
    )
    slide_re = re.compile(r"ppt/slides/slide(\d+)\.xml$")
    slides: list[tuple[int, str]] = []
    for name in pkg.names:
        match = slide_re.match(name)
        if match:
            slides.append((int(match.group(1)), name))
    slides.sort()
    slide_count = len(slides)
    warnings: list[tuple[str, str]] = []
    if _has_macro_part(pkg):
        warnings.append(("macros_detected_not_executed", "The package contains a VBA macro part; it was not executed."))

    selection = select_page_positions(slide_count, max_page_samples, seed, page_sample_threshold)
    sampled = selection is not None
    page_sample = None
    if selection is not None:
        positions, derived = selection
        page_sample = {"strategy": "seeded_random", "positions": positions, "seed": derived}
        chosen = [(position, slides[position - 1][1]) for position in positions]
        warnings.append(
            (
                "long_document_page_sampled",
                "Long presentation was sampled at the recorded slide positions; text metrics are inferred from the sample.",
            )
        )
    else:
        chosen = [(index + 1, name) for index, (_, name) in enumerate(slides)]

    pieces: list[str] = []
    table_count = 0
    for _, name in chosen:
        guard.check()
        root = pkg.xml(name, guard)

        def on_tag(tag: str, exiting: bool, elem: ET.Element) -> None:
            nonlocal table_count
            if exiting:
                if tag == "p":
                    pieces.append("\n")
            else:
                if tag == "tbl":
                    table_count += 1
                elif tag == "br":
                    pieces.append("\n")

        def on_text(text: str) -> None:
            pieces.append(text)

        _safe_walk(root, guard, on_text, on_tag)

    text = "".join(pieces)
    truncated = False
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS]
        truncated = True
    if truncated:
        warnings.append(("text_extraction_truncated", "Extracted text exceeded the per-file character cap and was truncated."))

    images = _image_part_count(pkg)
    complex_layout = (
        table_count >= 2
        or (table_count >= 1 and images >= 1)
        or images >= 5
    )
    return ParsedDocument(
        detected_format="ppt",
        text=text,
        page_count=slide_count,
        page_count_basis="measured",
        slide_count=slide_count,
        table_count=table_count,
        image_count=None if sampled else images,
        scan_classification="text_based",
        scan_basis="inferred",
        has_complex_layout=complex_layout,
        page_sample=page_sample,
        text_truncated=truncated,
        sampled_pages=sampled,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------
def _shared_strings(pkg: _Package, guard: TimeoutGuard) -> list[str]:
    if not pkg.has("xl/sharedStrings.xml"):
        return []
    root = pkg.xml("xl/sharedStrings.xml", guard)
    strings: list[str] = []
    for si in root:
        if _local(si.tag) != "si":
            continue
        parts = [node.text or "" for node in si.iter() if _local(node.tag) == "t"]
        strings.append("".join(parts))
    return strings


def _sheet_parts(pkg: _Package, guard: TimeoutGuard) -> list[str]:
    """Ordered worksheet part names from workbook relationships, else listing."""
    ordered: list[str] = []
    if pkg.has("xl/workbook.xml") and pkg.has("xl/_rels/workbook.xml.rels"):
        try:
            workbook = pkg.xml("xl/workbook.xml", guard)
            rels = pkg.xml("xl/_rels/workbook.xml.rels", guard)
        except FileFailure:
            workbook = rels = None
        if workbook is not None and rels is not None:
            targets: dict[str, str] = {}
            for rel in rels:
                if _local(rel.tag) != "Relationship":
                    continue
                rel_id = rel.attrib.get("Id")
                target = rel.attrib.get("Target")
                if not rel_id or not target:
                    continue
                if target.startswith("/"):
                    candidate = target.lstrip("/")
                else:
                    candidate = posixpath.normpath(posixpath.join("xl", target))
                if candidate.startswith("xl/") and ".." not in candidate.split("/") and pkg.has(candidate):
                    targets[rel_id] = candidate
            for sheet in workbook.iter():
                if _local(sheet.tag) != "sheet":
                    continue
                rid = _attr(sheet, "id")
                if rid and rid in targets and targets[rid] not in ordered:
                    ordered.append(targets[rid])
    if not ordered:
        found: list[tuple[int, str]] = []
        for name in pkg.names:
            match = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", name)
            if match:
                found.append((int(match.group(1)), name))
        ordered = [name for _, name in sorted(found)]
    return ordered


def parse_xlsx(
    data: bytes, *, max_entries: int, max_uncompressed: int, max_ratio: float, guard: TimeoutGuard
) -> ParsedDocument:
    pkg = _Package(
        data,
        max_entries=max_entries,
        max_uncompressed=max_uncompressed,
        max_ratio=max_ratio,
        guard=guard,
    )
    sheets = _sheet_parts(pkg, guard)
    if not sheets:
        raise FileFailure("corrupt", "xlsx_no_sheets")
    shared = _shared_strings(pkg, guard)
    pieces: list[str] = []
    merged_cells = 0
    formulas = 0
    piece_chars = 0
    for name in sheets:
        guard.check()
        root = pkg.xml(name, guard)
        if piece_chars > MAX_EXTRACTED_CHARS * 2:
            break
        for row in root.iter():
            tag = _local(row.tag)
            if tag == "mergeCell":
                merged_cells += 1
                continue
            if tag != "row":
                continue
            values: list[str] = []
            for cell in row:
                if _local(cell.tag) != "c":
                    continue
                cell_type = cell.attrib.get("t")
                value = ""
                inline_text: list[str] = []
                for child in cell:
                    child_tag = _local(child.tag)
                    if child_tag == "v":
                        value = child.text or ""
                    elif child_tag == "is":
                        inline_text = [n.text or "" for n in child.iter() if _local(n.tag) == "t"]
                    elif child_tag == "f":
                        formulas += 1
                if cell_type == "s":
                    try:
                        value = shared[int(value)]
                    except (ValueError, IndexError):
                        value = ""
                elif cell_type == "inlineStr":
                    value = "".join(inline_text)
                elif cell_type == "b":
                    value = "TRUE" if value == "1" else "FALSE"
                values.append(value)
            line = "\t".join(values).rstrip("\t")
            pieces.append(line + "\n")
            piece_chars += len(line) + 1
            if piece_chars > MAX_EXTRACTED_CHARS * 2:
                break

    text = "".join(pieces)
    truncated = False
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS]
        truncated = True

    sheet_count = len(sheets)
    images = _image_part_count(pkg)
    complex_layout = sheet_count >= 2 or images >= 1 or merged_cells >= 3
    warnings: list[tuple[str, str]] = []
    if _has_macro_part(pkg):
        warnings.append(("macros_detected_not_executed", "The package contains a VBA macro part; it was not executed."))
    if formulas:
        warnings.append(("formulas_not_evaluated", "Cell formulas were not evaluated; only cached values were read."))
    if truncated:
        warnings.append(("text_extraction_truncated", "Extracted text exceeded the per-file character cap and was truncated."))
    return ParsedDocument(
        detected_format="excel",
        text=text,
        page_count=None,
        page_count_basis="unknown",
        sheet_count=sheet_count,
        table_count=sheet_count,
        image_count=images,
        scan_classification="text_based",
        scan_basis="inferred",
        has_complex_layout=complex_layout,
        text_truncated=truncated,
        warnings=warnings,
    )
