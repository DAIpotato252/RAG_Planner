"""Bounded, pure-stdlib PDF text-layer extraction.

This is a pragmatic parser: it scans indirect objects, resolves the page
tree, decodes FlateDecode content streams and extracts text-showing operators
(``Tj``/``TJ``/``'``/``"``), honouring ToUnicode CMaps for simple and
Type0 fonts.  It never executes JavaScript, never follows external streams
and never renders pages.  Encrypted PDFs, corrupt structures and oversized
streams raise :class:`FileFailure`.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass

from .errors import FileFailure
from .metrics import MAX_EXTRACTED_CHARS, ParsedDocument
from .pagination import select_page_positions
from .safety import TimeoutGuard

PDF_STREAM_MAX_BYTES = 64 * 1024 * 1024
PDF_STREAM_MAX_RATIO = 1000.0
OBJ_RE = re.compile(rb"(?<![0-9])(\d+)\s+(\d+)\s+obj\b")
REF_RE = re.compile(r"(\d+)\s+\d+\s+R")
NAME_RE = re.compile(r"/([^\s/\[\]()<>{}%]+)")
NUMBER_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)")
TOKEN_RE = re.compile(r"[A-Za-z'\"*0-9]+")


@dataclass
class _PdfObject:
    number: int
    dictionary: str
    raw_stream: bytes | None = None


class _FontInfo:
    __slots__ = ("mapping", "two_byte")

    def __init__(self, mapping: dict[int, str] | None = None, two_byte: bool = False) -> None:
        self.mapping = mapping or {}
        self.two_byte = two_byte


def _skip_ws(text: str, index: int) -> int:
    n = len(text)
    while index < n and text[index] in " \t\r\n\f\x00":
        index += 1
    return index


def _balanced(text: str, start: int, open_tok: str, close_tok: str) -> tuple[str, int]:
    """Return (inner, index_after_close) for balanced delimiters starting at start."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        if text.startswith(open_tok, i):
            depth += 1
            i += len(open_tok)
        elif text.startswith(close_tok, i):
            depth -= 1
            i += len(close_tok)
            if depth <= 0:
                return text[start + len(open_tok) : i - len(close_tok)], i
        else:
            i += 1
    return text[start + len(open_tok) :], n


def _find_key(dictionary: str, key: str) -> str | None:
    """Return the raw value text that follows ``/key`` in a dictionary."""
    pattern = re.compile(r"/" + re.escape(key) + r"(?![A-Za-z0-9_])")
    match = pattern.search(dictionary)
    if not match:
        return None
    i = _skip_ws(dictionary, match.end())
    n = len(dictionary)
    if i >= n:
        return None
    if dictionary.startswith("<<", i):
        inner, end = _balanced(dictionary, i, "<<", ">>")
        return "<<" + inner + ">>"
    if dictionary[i] == "[":
        inner, end = _balanced(dictionary, i, "[", "]")
        return "[" + inner + "]"
    if dictionary[i] == "/":
        nm = NAME_RE.match(dictionary, i)
        return nm.group(0) if nm else None
    if dictionary[i] == "(":
        return None
    ref = REF_RE.match(dictionary, i)
    if ref:
        return ref.group(0)
    token = re.match(r"[^\s/\[\]<>()]+", dictionary[i:])
    return token.group(0) if token else None


def _dict_ref_id(value: str | None) -> int | None:
    if value is None:
        return None
    m = REF_RE.fullmatch(value.strip())
    return int(m.group(1)) if m else None


def _dict_inline(value: str | None) -> str | None:
    if value is not None and value.startswith("<<") and value.endswith(">>"):
        return value
    return None


class _PdfReader:
    def __init__(self, data: bytes, guard: TimeoutGuard) -> None:
        self.data = data
        self.guard = guard
        self.objects: dict[int, _PdfObject] = {}
        self._decoded: dict[int, bytes | None] = {}
        self._objects_scanned = 0

    # -- object scanning -------------------------------------------------
    def scan_objects(self) -> None:
        data = self.data
        pos = 0
        size = len(data)
        while pos < size:
            self._objects_scanned += 1
            if self._objects_scanned % 32 == 0:
                self.guard.check()
            match = OBJ_RE.search(data, pos)
            if not match:
                break
            number = int(match.group(1))
            body_start = match.end()
            endobj = data.find(b"endobj", body_start)
            stream_pos = data.find(b"stream", body_start)
            if stream_pos != -1 and (endobj == -1 or stream_pos < endobj):
                # Make sure this is the "stream" keyword, not part of a name.
                before = data[max(body_start, stream_pos - 1) : stream_pos]
                if before not in (b"\n", b"\r", b" ", b"\t"):
                    stream_pos = -1
            if stream_pos != -1 and (endobj == -1 or stream_pos < endobj):
                dictionary = data[body_start:stream_pos].decode("latin1", "replace")
                stream_start = stream_pos + 6
                if data[stream_start : stream_start + 2] == b"\r\n":
                    stream_start += 2
                elif data[stream_start : stream_start + 1] in (b"\n", b"\r"):
                    stream_start += 1
                endstream = data.find(b"endstream", stream_start)
                if endstream == -1:
                    raise FileFailure("corrupt", "pdf_stream_truncated")
                raw = data[stream_start:endstream]
                if raw.endswith(b"\r\n"):
                    raw = raw[:-2]
                elif raw.endswith(b"\n") or raw.endswith(b"\r"):
                    raw = raw[:-1]
                after = data.find(b"endobj", endstream + 9)
                pos = after + 6 if after != -1 else endstream + 9
                self.objects[number] = _PdfObject(number, dictionary, raw)
            else:
                if endobj == -1:
                    break
                dictionary = data[body_start:endobj].decode("latin1", "replace")
                self.objects[number] = _PdfObject(number, dictionary, None)
                pos = endobj + 6
        if not self.objects:
            raise FileFailure("corrupt", "pdf_no_objects")

    # -- streams ---------------------------------------------------------
    def stream_bytes(self, number: int) -> bytes:
        obj = self.objects.get(number)
        if obj is None:
            raise FileFailure("corrupt", "pdf_missing_stream")
        if obj.raw_stream is None:
            raise FileFailure("corrupt", "pdf_expected_stream")
        if number in self._decoded:
            cached = self._decoded[number]
            if cached is None:
                raise FileFailure("corrupt", "pdf_stream_decode_failed")
            return cached
        raw = obj.raw_stream
        dictionary = obj.dictionary
        filters = self._filters(dictionary)
        decoded = raw
        if filters:
            if any(name not in ("FlateDecode", "Fl") for name in filters):
                self._decoded[number] = None
                raise FileFailure("corrupt", "pdf_unsupported_filter")
            try:
                dec = zlib.decompressobj()
                out = dec.decompress(raw, PDF_STREAM_MAX_BYTES + 1)
                if len(out) > PDF_STREAM_MAX_BYTES:
                    raise FileFailure("corrupt", "pdf_stream_too_large")
                tail = dec.flush(PDF_STREAM_MAX_BYTES + 1 - len(out))
            except zlib.error:
                self._decoded[number] = None
                raise FileFailure("corrupt", "pdf_stream_decode_failed") from None
            out += tail
            if len(out) > PDF_STREAM_MAX_BYTES:
                raise FileFailure("corrupt", "pdf_stream_too_large")
            if len(raw) > 0 and len(out) / max(1, len(raw)) > PDF_STREAM_MAX_RATIO and len(out) > 1_000_000:
                raise FileFailure("corrupt", "pdf_stream_decompression_ratio")
            decoded = out
        self._decoded[number] = decoded
        return decoded

    @staticmethod
    def _filters(dictionary: str) -> list[str]:
        value = _find_key(dictionary, "Filter")
        if value is None:
            return []
        return NAME_RE.findall(value)

    # -- object streams --------------------------------------------------
    def expand_object_streams(self) -> None:
        for number, obj in list(self.objects.items()):
            if number not in self.objects:
                continue
            if not re.search(r"/Type\s*/ObjStm\b", obj.dictionary):
                continue
            try:
                data = self.stream_bytes(number)
            except FileFailure:
                continue
            count_value = _find_key(obj.dictionary, "N")
            first_value = _find_key(obj.dictionary, "First")
            try:
                count = int(count_value) if count_value else 0
                first = int(first_value) if first_value else 0
            except ValueError:
                continue
            header = data[:first].decode("latin1", "replace")
            numbers = re.findall(r"\d+", header)
            pairs = []
            for i in range(0, min(len(numbers), count * 2) - 1, 2):
                pairs.append((int(numbers[i]), int(numbers[i + 1])))
            for index, (inner_number, offset) in enumerate(pairs):
                start = first + offset
                end = first + pairs[index + 1][1] if index + 1 < len(pairs) else len(data)
                if inner_number not in self.objects and end > start:
                    self.objects[inner_number] = _PdfObject(
                        inner_number, data[start:end].decode("latin1", "replace"), None
                    )

    def is_encrypted(self) -> bool:
        if re.search(rb"/Encrypt\s*(?:\d+\s+\d+\s+R|<<)", self.data):
            return True
        for obj in self.objects.values():
            if re.search(r"/Type\s*/XRef\b", obj.dictionary) and "/Encrypt" in obj.dictionary:
                return True
        return False

    # -- page tree -------------------------------------------------------
    def collect_pages(self) -> list[tuple[int, str | None]]:
        catalog_ids = [
            number
            for number, obj in self.objects.items()
            if re.search(r"/Type\s*/Catalog\b", obj.dictionary)
        ]
        pages: list[tuple[int, str | None]] = []
        visited: set[int] = set()

        def walk(node_id: int, inherited_resources: str | None, depth: int) -> None:
            if node_id in visited or depth > 64:
                return
            visited.add(node_id)
            self.guard.check()
            node = self.objects.get(node_id)
            if node is None:
                return
            dictionary = node.dictionary
            resources = inherited_resources
            res_value = _find_key(dictionary, "Resources")
            if res_value is not None:
                inline = _dict_inline(res_value)
                if inline is not None:
                    resources = inline
                else:
                    ref = _dict_ref_id(res_value)
                    if ref is not None and ref in self.objects:
                        candidate = _dict_inline("<<" + self.objects[ref].dictionary + ">>")
                        resources = candidate
            kids = _find_key(dictionary, "Kids")
            if kids is not None and re.search(r"/Type\s*/Pages\b", dictionary):
                for ref in REF_RE.finditer(kids):
                    walk(int(ref.group(1)), resources, depth + 1)
                return
            if re.search(r"/Type\s*/Page\b", dictionary) or kids is None:
                pages.append((node_id, resources))

        for catalog_id in catalog_ids:
            catalog = self.objects[catalog_id]
            root = _dict_ref_id(_find_key(catalog.dictionary, "Pages"))
            if root is not None:
                walk(root, None, 0)
            if pages:
                break
        if not pages:
            # Fallback: loose /Type /Page objects in ascending object order.
            for number in sorted(self.objects):
                obj = self.objects[number]
                if re.search(r"/Type\s*/Page\b", obj.dictionary):
                    resources_value = _find_key(obj.dictionary, "Resources")
                    resources = _dict_inline(resources_value)
                    if resources is None:
                        ref = _dict_ref_id(resources_value)
                        if ref is not None and ref in self.objects:
                            resources = "<<" + self.objects[ref].dictionary + ">>"
                    pages.append((number, resources))
        return pages

    # -- fonts -----------------------------------------------------------
    def _font_resources(self, resources: str | None) -> dict[str, _FontInfo]:
        fonts: dict[str, _FontInfo] = {}
        if not resources:
            return fonts
        font_value = _find_key(resources, "Font")
        font_dict: str | None = None
        if font_value is not None:
            inline = _dict_inline(font_value)
            if inline is not None:
                font_dict = inline
            else:
                ref = _dict_ref_id(font_value)
                if ref is not None and ref in self.objects:
                    font_dict = "<<" + self.objects[ref].dictionary + ">>"
        if not font_dict:
            return fonts
        for match in re.finditer(r"/([^\s/\[\]()<>{}%]+)\s+(\d+)\s+\d+\s+R", font_dict):
            name = match.group(1)
            font_id = int(match.group(2))
            font = self.objects.get(font_id)
            if font is None:
                continue
            mapping: dict[int, str] | None = None
            two_byte = bool(
                re.search(r"/Subtype\s*/Type0\b", font.dictionary)
                or re.search(r"/Encoding\s*/Identity-[HV]\b", font.dictionary)
            )
            tounicode = _dict_ref_id(_find_key(font.dictionary, "ToUnicode"))
            if tounicode is not None:
                try:
                    cmap_bytes = self.stream_bytes(tounicode)
                    mapping, cmap_two_byte = _parse_cmap(cmap_bytes)
                    two_byte = two_byte or cmap_two_byte
                except FileFailure:
                    mapping = None
            fonts[name] = _FontInfo(mapping, two_byte)
        return fonts

    def _image_count(self, resources: str | None) -> int:
        if not resources:
            return 0
        xobject_value = _find_key(resources, "XObject")
        if xobject_value is None:
            return 0
        xobject_dict: str | None = _dict_inline(xobject_value)
        if xobject_dict is None:
            ref = _dict_ref_id(xobject_value)
            if ref is not None and ref in self.objects:
                xobject_dict = "<<" + self.objects[ref].dictionary + ">>"
        if not xobject_dict:
            return 0
        count = 0
        for match in re.finditer(r"/([^\s/\[\]()<>{}%]+)\s+(\d+)\s+\d+\s+R", xobject_dict):
            obj = self.objects.get(int(match.group(2)))
            if obj is not None and re.search(r"/Subtype\s*/Image\b", obj.dictionary):
                count += 1
        return count

    def _content_refs(self, page_dictionary: str) -> list[int]:
        value = _find_key(page_dictionary, "Contents")
        if value is None:
            return []
        refs: list[int] = []
        if value.startswith("["):
            refs = [int(m.group(1)) for m in REF_RE.finditer(value)]
        else:
            ref = _dict_ref_id(value)
            if ref is not None:
                refs = [ref]
        return refs

    def extract_page(self, page_id: int, resources: str | None) -> tuple[str, int]:
        page = self.objects.get(page_id)
        if page is None:
            return "", 0
        fonts = self._font_resources(resources)
        images = self._image_count(resources)
        pieces: list[bytes] = []
        for ref in self._content_refs(page.dictionary):
            try:
                pieces.append(self.stream_bytes(ref))
            except FileFailure:
                continue
        content = b"\n".join(pieces).decode("latin1", "replace")
        text = _extract_text(content, fonts, self.guard)
        return text, images


def _parse_hex_text(hex_text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", hex_text)
    if not cleaned:
        return ""
    if len(cleaned) % 2:
        cleaned += "0"
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        return ""
    return raw.decode("utf-16-be", "ignore")


def _parse_cmap(data: bytes) -> tuple[dict[int, str], bool]:
    text = data.decode("latin1", "replace")
    mapping: dict[int, str] = {}
    two_byte = False
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            code = int(src, 16)
            if len(src) >= 4:
                two_byte = True
            mapping[code] = _parse_hex_text(dst)
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for match in re.finditer(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[([^\]]*)\])",
            block,
        ):
            try:
                start = int(match.group(1), 16)
                end = int(match.group(2), 16)
            except ValueError:
                continue
            if len(match.group(1)) >= 4:
                two_byte = True
            if end < start or end - start > 65535:
                continue
            if match.group(3) is not None:
                base_text = _parse_hex_text(match.group(3))
                if len(base_text) == 1:
                    base_code = ord(base_text)
                    for offset in range(end - start + 1):
                        mapping[start + offset] = chr(base_code + offset)
                elif base_text:
                    mapping[start] = base_text
            else:
                items = re.findall(r"<([0-9A-Fa-f]+)>", match.group(4) or "")
                for offset, item in enumerate(items):
                    if start + offset > end:
                        break
                    mapping[start + offset] = _parse_hex_text(item)
    return mapping, two_byte


def _read_literal(content: str, index: int) -> tuple[bytes, int]:
    out = bytearray()
    depth = 1
    i = index + 1
    n = len(content)
    escapes = {"n": 10, "r": 13, "t": 9, "b": 8, "f": 12}
    while i < n:
        char = content[i]
        if char == "\\":
            i += 1
            if i >= n:
                break
            esc = content[i]
            if esc in escapes:
                out.append(escapes[esc])
                i += 1
            elif esc in "()\\":
                out.append(ord(esc))
                i += 1
            elif esc == "\r":
                i += 1
                if i < n and content[i] == "\n":
                    i += 1
            elif esc == "\n":
                i += 1
            elif esc in "01234567":
                digits = ""
                while i < n and len(digits) < 3 and content[i] in "01234567":
                    digits += content[i]
                    i += 1
                out.append(int(digits, 8) & 0xFF)
            else:
                out.append(ord(esc) & 0xFF)
                i += 1
        elif char == "(":
            depth += 1
            out.append(0x28)
            i += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return bytes(out), i + 1
            out.append(0x29)
            i += 1
        else:
            out.append(ord(char) & 0xFF)
            i += 1
    return bytes(out), n


def _hex_bytes(hex_text: str) -> bytes:
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", hex_text)
    if len(cleaned) % 2:
        cleaned += "0"
    try:
        return bytes.fromhex(cleaned)
    except ValueError:
        return b""


def _tokens(content: str):
    i = 0
    n = len(content)
    while i < n:
        char = content[i]
        if char in " \t\r\n\f\x00":
            i += 1
            continue
        if char == "%":
            end = content.find("\n", i)
            i = n if end == -1 else end + 1
            continue
        if char == "(":
            data, i = _read_literal(content, i)
            yield "str", data
            continue
        if char == "<":
            if content.startswith("<<", i):
                _, i = _balanced(content, i, "<<", ">>")
                continue
            end = content.find(">", i + 1)
            if end == -1:
                end = n
            yield "str", _hex_bytes(content[i + 1 : end])
            i = end + 1
            continue
        if char == ">":
            i += 2 if content.startswith(">>", i) else 1
            continue
        if char == "[":
            yield "[", None
            i += 1
            continue
        if char == "]":
            yield "]", None
            i += 1
            continue
        if char == "/":
            match = NAME_RE.match(content, i)
            if match:
                yield "name", match.group(1)
                i = match.end()
                continue
            i += 1
            continue
        if char in "+-.0123456789":
            match = NUMBER_RE.match(content, i)
            if match:
                try:
                    yield "num", float(match.group(0))
                except ValueError:
                    pass
                i = match.end()
                continue
        match = TOKEN_RE.match(content, i)
        if match:
            token = match.group(0)
            i = match.end()
            if token in ("true", "false", "null"):
                continue
            yield "op", token
            continue
        i += 1


def _decode_pdf_bytes(data: bytes, font: _FontInfo | None) -> str:
    if font is not None and font.mapping:
        out: list[str] = []
        if font.two_byte:
            for i in range(0, len(data) - 1, 2):
                code = (data[i] << 8) | data[i + 1]
                char = font.mapping.get(code)
                if char:
                    out.append(char)
            return "".join(out)
        for byte in data:
            char = font.mapping.get(byte)
            if char:
                out.append(char)
            elif 32 <= byte < 127:
                out.append(chr(byte))
        return "".join(out)
    if font is not None and font.two_byte:
        return ""
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "ignore")
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", "ignore")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin1")


def _extract_text(content: str, fonts: dict[str, _FontInfo], guard: TimeoutGuard) -> str:
    pieces: list[str] = []
    args: list[tuple[str, object]] = []
    stack: list[list[tuple[str, object]]] = []
    current_font: str | None = None
    steps = 0

    def add(text: str) -> None:
        if text:
            pieces.append(text)

    def decode(kind: str, value: object) -> None:
        if kind == "str":
            add(_decode_pdf_bytes(value, fonts.get(current_font)) if current_font else _decode_pdf_bytes(value, None))

    for kind, value in _tokens(content):
        steps += 1
        if steps % 4096 == 0:
            guard.check()
        if kind == "[":
            stack.append([])
        elif kind == "]":
            array = stack.pop() if stack else []
            (stack[-1] if stack else args).append(("arr", array))
        elif kind in ("str", "name", "num"):
            (stack[-1] if stack else args).append((kind, value))
        elif kind == "op" and not stack:
            op = value
            if op == "Tf":
                names = [v for k, v in args if k == "name"]
                if names:
                    current_font = str(names[-1])
            elif op == "Tj":
                for k, v in reversed(args):
                    if k == "str":
                        decode(k, v)
                        break
            elif op == "TJ":
                for k, v in reversed(args):
                    if k == "arr":
                        for kk, vv in v:  # type: ignore[union-attr]
                            if kk == "str":
                                decode(kk, vv)
                            elif kk == "num" and isinstance(vv, float) and vv < -200:
                                add(" ")
                        break
            elif op in ("'", '"'):
                for k, v in reversed(args):
                    if k == "str":
                        add("\n")
                        decode(k, v)
                        break
            elif op in ("Td", "TD", "T*", "Tm", "ET"):
                if pieces and not pieces[-1].endswith("\n"):
                    add("\n")
            args = []
    text = "".join(pieces)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def parse_pdf(
    data: bytes,
    *,
    guard: TimeoutGuard,
    seed: int,
    page_sample_threshold: int,
    max_page_samples: int,
    max_text_chars: int = MAX_EXTRACTED_CHARS,
) -> ParsedDocument:
    """Parse a PDF byte buffer into a :class:`ParsedDocument`."""
    if not data.startswith(b"%PDF-"):
        raise FileFailure("corrupt", "pdf_bad_header")
    reader = _PdfReader(data, guard)
    reader.scan_objects()
    if reader.is_encrypted():
        raise FileFailure("encrypted", "pdf_encrypted")
    reader.expand_object_streams()
    pages = reader.collect_pages()
    if not pages:
        raise FileFailure("corrupt", "pdf_no_pages")
    page_count = len(pages)
    selection = select_page_positions(
        page_count, max_page_samples, seed, page_sample_threshold
    )
    sampled_pages = selection is not None
    page_sample: dict[str, object] | None = None
    if selection is not None:
        positions, derived = selection
        page_sample = {"strategy": "seeded_random", "positions": positions, "seed": derived}
        selected_pages = [(position, pages[position - 1]) for position in positions]
    else:
        selected_pages = [(index + 1, entry) for index, entry in enumerate(pages)]

    texts: list[str] = []
    image_pages = 0
    total_images = 0
    for _, (page_id, resources) in selected_pages:
        guard.check()
        text, images = reader.extract_page(page_id, resources)
        texts.append(text)
        total_images += images
        if images > 0:
            image_pages += 1

    text = "\n\n".join(t for t in texts if t)
    truncated = False
    if len(text) > max_text_chars:
        text = text[:max_text_chars]
        truncated = True

    analyzed = len(selected_pages)
    text_pages = sum(1 for t in texts if len("".join(t.split())) >= 20)
    if text_pages == 0:
        scan = "scanned" if image_pages > 0 else "text_based"
    elif image_pages > 0 and text_pages < analyzed:
        scan = "mixed"
    else:
        scan = "text_based"
    complex_layout = (image_pages > 0 and text_pages > 0) or image_pages >= 3

    warnings: list[tuple[str, str]] = []
    if sampled_pages:
        warnings.append(
            (
                "long_document_page_sampled",
                "Long PDF was sampled at the recorded page positions; text metrics are inferred from the sample.",
            )
        )
    if truncated:
        warnings.append(
            (
                "text_extraction_truncated",
                "Extracted text exceeded the per-file character cap and was truncated.",
            )
        )

    return ParsedDocument(
        detected_format="pdf",
        text=text,
        page_count=page_count,
        page_count_basis="measured",
        image_count=None if sampled_pages else total_images,
        scan_classification=scan,
        scan_basis="inferred" if sampled_pages else "measured",
        has_complex_layout=complex_layout,
        page_sample=page_sample,
        text_truncated=truncated,
        sampled_pages=sampled_pages,
        warnings=warnings,
    )
