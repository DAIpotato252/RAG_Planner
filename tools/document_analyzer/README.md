# Stage-5 local document analyzer (`tools/document_analyzer`)

Offline, **standard-library-only** document analyzer for the RAG Planner wizard.
It reads source documents read-only, draws a reproducible stratified sample,
detects format and content, runs a fixed trial chunking measurement, extrapolates
to the full-corpus range supplied by the enterprise, and writes one versioned
`DocumentProfile` JSON document.

No networking module is imported anywhere in this package or its CLI. The
analyzer never executes macros/scripts, never loads external resources, never
performs OCR, and never writes into the scanned directory or next to inputs.

## Command line

```text
python tools/analyze_documents.py --directory <DIR> --output <FILE> [options]
python tools/analyze_documents.py --input <FILE> [--input <FILE> ...] --output <FILE> [options]
```

- `--input` (repeatable) and `--directory` (exactly one) are mutually exclusive.
- `--output` is required and must not be inside the scanned directory, equal to
  an input file, a symlink/junction, or a directory. Written atomically via a
  temporary file in the output directory and `os.replace`.
- `--workdir` is the base for relative arguments (default: current directory).
- `--config <FILE>` loads a JSON configuration snapshot; explicit CLI flags
  override the file. Unknown keys, duplicate keys, non-finite numbers and
  secret-like values are rejected.
- `--version` prints `document-analyzer 0.1.0`.

Relative and absolute path arguments are checked: `..` segments are rejected,
as are symlinks/junctions/mount reparse points for inputs and the selected
directory. During a directory walk, links are skipped (never followed) and
reported via the `links_skipped` warning. Rule files (`Thumbs.db`, `desktop.ini`,
`~$*`, `.DS_Store`, `.git`, `__pycache__`, etc.) are excluded with a warning.

### Exit codes and errors

| Code | Meaning |
| --- | --- |
| 0 | Success. stdout carries a small JSON summary (`ok: true`, counts, sampling, chunk basis, confidence). |
| 2 | Invalid arguments/configuration or rejected unsafe path (`--input`/`--directory` mode errors, traversal, symlink, output inside input, invalid limits, ...). |
| 3 | Output could not be written (`output_write_failed`, `output_is_directory`, ...). |
| 1 | Unexpected internal error (only the exception type name is reported). |

Errors are printed to stderr as one JSON line and never include tracebacks,
source text or absolute source paths:

```json
{"ok": false, "error": {"code": "path_traversal_rejected", "message": "..."}}
```

## Settings (CLI flags / config keys)

All settings use kebab-case flags (`--max-file-size-bytes`) and snake_case
config keys (`max_file_size_bytes`). Defaults live in `config.py`.

| Setting | Default | Notes |
| --- | --- | --- |
| `seed` | 20261215 | 0..2_147_483_647; drives stratified sampling and page sampling. |
| `strategy` | `stratified` | `stratified` or `full`. |
| `source_label` | `selected_documents` | Sanitized label only; no directory path is stored. |
| `representativeness` | null | Default: `partial_types` for a directory, `temporary_sample` for explicit files. |
| `config_version` | `1.0.0` | Version string recorded in the snapshot. |
| `max_scan_entries` | 10000 | Hard cap on directory entries visited. |
| `max_selected_files` | 100 | Sampling quota (1..500). |
| `max_file_size_bytes` | 50 MiB | Larger candidates are not selected (`file_too_large`). |
| `max_total_bytes` | 500 MiB | Total selected bytes budget. |
| `max_depth` | 8 | Directory recursion depth; `0` = top level only. |
| `parse_timeout_seconds` | 30 | Cooperative per-file deadline; `0` disables the deadline. |
| `ooxml_max_uncompressed_bytes` | 200 MiB | Per-entry and aggregate uncompressed ZIP size. |
| `ooxml_max_compression_ratio` | 100 | Applies to entries larger than 64 KiB (1.0..10000). |
| `ooxml_max_entries` | 10000 | Maximum ZIP entries. |
| `page_sample_threshold` | 20 | Documents with more pages/slides are page-sampled. |
| `max_page_samples` | 12 | Maximum sampled page positions. |
| `chunk_strategy` | `fixed_chars` | `fixed_chars`, `paragraph`, `recursive_chars`, `structure_aware`. |
| `chunk_target_chars` | 800 | Trial chunk target. |
| `chunk_overlap_chars` | 100 | Must be smaller than the target. |
| `full_file_count` | null | Enterprise-provided full corpus file count. |
| `full_total_bytes` | null | Enterprise-provided full corpus total bytes. |
| `full_pages_min` / `full_pages_max` | null | Must be provided together; min <= max. |
| `created_at` | null | Fixed ISO-8601 UTC timestamp for reproducible output; default is now. |

## Formats and handling

Detection uses the extension plus magic bytes for OOXML/PDF/unknown extensions.

| Format | Detection | Handling |
| --- | --- | --- |
| PDF | `.pdf` / `%PDF-` | Pragmatic pure-Python parser: scans indirect objects, page tree, FlateDecode content streams, `Tj`/`TJ` text operators, ToUnicode CMaps. Encrypted (`/Encrypt`) → failed `encrypted`. Corrupt structure → failed `corrupt`. Image-only pages without a text layer → scan classification `scanned`; text/language/density/chunk metrics stay `unknown`/`null` (no OCR). Pages over `page_sample_threshold` are sampled at first/middle/last plus seeded random positions recorded in `page_sample`; text metrics then get basis `inferred`. |
| DOCX/DOCM | `.docx` / `.docm` | Safe OOXML ZIP/XML: reads `word/document.xml`, headers/footers and `w:t` text; tables, images, text boxes, multi-column layouts are counted/flagged. DTD/XXE rejected (`ooxml_dtd_rejected`, failed `corrupt`). External relationships are never fetched. VBA parts are never executed (`macros_detected_not_executed`). |
| PPTX/PPTM | `.pptx` / `.pptm` | Reads `ppt/slides/slideN.xml` text; slide count measured; long decks are page-sampled like PDF. |
| XLSX/XLSM | `.xlsx` / `.xlsm` | Reads worksheets via workbook relationships (or sheet order); cached cell values extracted; formulas are **not** evaluated (`formulas_not_evaluated`). |
| TXT/Markdown/CSV/TSV/log/RST | by extension | UTF-8 (with BOM detection) / UTF-16 BOM; undecodable bytes fail as `corrupt` rather than guessing. |
| HTML/HTM/XHTML | by extension | `html.parser` only; script/style text is excluded; no external resource is loaded; decode failures fail as `corrupt`. |
| Images (`.png/.jpg/.jpeg/.tif/.tiff/.bmp/.gif/.webp`) | by extension or magic | Magic-number sanity check, scan classification `image_based`; no OCR, text/chunk/token unknown. |
| Legacy `.doc/.ppt/.xls` | by extension | Recognized and recorded as **not selected**, reason `unsupported_format`. |
| Unknown / other (`.eml`, `.odt`, `.rtf`, ...) | by extension/sniff | Not selected, reason `unsupported_format`; never disguised as success. |
| OLE-encrypted OOXML containers | OLE magic + `EncryptedPackage` marker | Failed `encrypted` before any parse attempt. |

OOXML ZIP guard failures: not-a-zip → `corrupt`; unsafe entry name → `corrupt`;
encrypted entry → `encrypted`; entry count, uncompressed size or compression
ratio over the limit → `other` (`ooxml_*` code). Every parse runs under the
cooperative timeout guard; an expired budget is a failed `parse_timeout`.

### Failure semantics

Failed, encrypted, corrupt, skipped, disappeared, permission-denied, timed-out
and unsupported files are recorded separately and are **never** counted as
zero-content files:

- `files[]` records carry `read_status` (`parsed` / `failed` / `skipped`),
  `failure_reason` and `metrics: null` for non-parsed records.
- `counts` has separate `discovered`, `selected`, `succeeded`, `failed`,
  `skipped` counters.
- Only parsed documents with known text enter `chunk_trial` and the
  extrapolation averages. Scanned/image-based documents with no text layer are
  excluded and force `chunk_trial.basis = "unknown"` with null statistics.
- A failed parse raises no exception past the file boundary; failures appear in
  warnings (`file_analysis_failures`) and reduce confidence.

## Sampling

- Candidates are grouped into strata by `detected_format` + `size_bucket`
  (`small` < 64 KiB, `medium` < 1 MiB, `large` < 16 MiB, `xlarge` >= 16 MiB).
  Stratification keys are recorded as `["detected_format", "size_bucket"]`.
- `stratified`: each eligible stratum gets at least one sample (when quota and
  byte budget allow); the remaining quota is distributed proportionally by
  largest remainder, and each stratum is shuffled reproducibly with a
  `random.Random` seeded from the base seed mixed with the stratum id.
  `full`: selects all eligible candidates up to quota and byte budgets (still
  shuffled reproducibly inside each stratum). `selection_method` records which
  applied. `random_not_selected` is used for candidates dropped at random.
- `sampling` records the candidate total, sampled total, not-sampled total and
  per-stratum `not_sampled_reason` (`unsupported_format`, `file_too_large`,
  `stratum_budget`, `quota_reached`, `random_not_selected`), plus strata
  counts. Fixed seed + fixed `created_at` yields byte-identical output.
- No absolute paths or file names are stored: records contain only sanitized
  extension labels, format, size, status, failure reason, metrics and page
  samples.

## Trial chunking, tokens and extrapolation

- Chunking is a fixed, deterministic string transform (no retrieval-quality
  claim; see the `no_retrieval_quality_claim` limitation). It reports per-file
  chunk count statistics (min/p50/p90/mean/max chars) and token estimates.
- Token estimates are heuristic character-count intervals, not a tokenizer:
  Chinese 1.5 chars/token, English 4.0, other letters 3.0; interval factors
  0.75 (lower) and 1.25 (upper). The estimator name and mixing proportions are
  recorded.
- Extrapolation (`doc_profile_extrapolation_v1`) multiplies per-file averages
  over parsed files by the enterprise-provided `full_file_count`:
  `estimated_total_tokens_* = avg_tokens_*_per_file * full_file_count`,
  `estimated_total_chunks = avg_chunks_per_file * full_file_count`. The
  interval is widened for small samples (< 5 files) and high failure rates
  (> 20% failed), and confidence is lowered accordingly. Without
  `full_file_count`, totals stay `unknown` (null) and confidence is `low`.
  Assumptions, coverage (candidate/sampled files, coverage ratio) and the full
  formula expression are stored in the profile.

## Profile structure

Output conforms to the `DocumentProfile` contract defined by T1
(`app/schemas/document_profile.py`, JSON Schema in `contracts/`, Pydantic
validator in `app/core/document_profile_validation.py`). Top-level keys:
`envelope` (schema/version/tool version, `analysis_id`, `trace_id`,
`created_at`, `config_snapshot` with `offline: true`,
`external_calls_enabled: false`, `follow_symlinks: false`), `sample`, `counts`,
`format_distribution`, `sampling`, `files`, `chunk_trial`, `extrapolation`,
`limitations`, `warnings`.

The analyzer itself writes plain JSON; tests reload every generated profile
through `app.core.document_profile_validation.parse_document_profile_json`.

## Verification

```text
.venv/Scripts/python.exe -m pytest tests/unit/test_document_analyzer.py -q
```

Coverage includes all supported formats, language ratios, scanned/encrypted/
corrupt/empty/unknown/legacy files, OOXML table/image complex layouts, page
sampling, chunk/token/extrapolation hand-computed statistics, reproducible
stratified sampling and strata coverage, failure-not-zero semantics, OOXML/HTML
safety (DTD/XXE rejected, external targets never fetched, macros not executed),
parse/timeout/size/entry/compression limits, symlink/junction and path-traversal
negative controls, source content/mtime preservation, zero-network static and
runtime checks, CLI error JSON with exit codes, and reloading output through the
contract validator.
