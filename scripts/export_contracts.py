"""Export (or verify) the public JSON Schemas from the runtime Pydantic models.

The schema is generated from the single source of truth
(``app.schemas.company_profile.CompanyProfile``, ``app.schemas.recommendation``,
``app.schemas.report``, the stage-5
``app.schemas.document_profile.DocumentProfile`` and the stage-6 contracts
``scoring``, ``cost_snapshot``, ``formula_registry``, ``report_export`` and
``recompute``) - never maintained by hand.

Usage:
    python scripts/export_contracts.py          # (re)generate contracts/company_profile.schema.json
    python scripts/export_contracts.py --check  # verify the checked-in file matches, exit 1 otherwise
    python scripts/export_contracts.py --contract all            # regenerate all contracts
    python scripts/export_contracts.py --contract all --check    # verify all contracts
    python scripts/export_contracts.py --contract report --check # verify one contract
    python scripts/export_contracts.py --contract document_profile --check # stage-5 contract
    python scripts/export_contracts.py --contract all --check    # verify every contract
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.schemas.company_profile import (  # noqa: E402
    export_company_profile_schema,
)
from app.schemas.benchmark_provenance import (  # noqa: E402
    export_benchmark_provenance_schema,
)
from app.schemas.costing import (  # noqa: E402
    export_cost_snapshot_schema,
    export_formula_registry_schema,
)
from app.schemas.document_profile import (  # noqa: E402
    export_document_profile_schema,
)
from app.schemas.recommendation import (  # noqa: E402
    export_recommendation_schema,
)
from app.schemas.report import export_report_schema  # noqa: E402
from app.schemas.report_export import (  # noqa: E402
    export_recompute_schema,
    export_report_export_schema,
)
from app.schemas.scoring import export_scoring_schema  # noqa: E402

CONTRACTS_DIR = ROOT / "contracts"

#: name -> (exporter, default filename).  The order is stable for ``--contract all``.
SCHEMA_REGISTRY: dict[str, tuple[object, str]] = {
    "company_profile": (export_company_profile_schema, "company_profile.schema.json"),
    "recommendation": (export_recommendation_schema, "recommendation.schema.json"),
    "report": (export_report_schema, "report.schema.json"),
}
#: Stage-5 contracts are registered separately so the stage-1..4 registry
#: (and its ``all`` behaviour/ids) stays byte-for-byte stable.
STAGE5_SCHEMA_REGISTRY: dict[str, tuple[object, str]] = {
    "document_profile": (
        export_document_profile_schema,
        "document_profile.schema.json",
    ),
}
#: Stage-6 contracts are registered separately so the legacy stage-1..5
#: registries and their ``all`` behaviour/ids stay stable.
STAGE6_SCHEMA_REGISTRY: dict[str, tuple[object, str]] = {
    "scoring": (export_scoring_schema, "scoring.schema.json"),
    "cost_snapshot": (export_cost_snapshot_schema, "cost_snapshot.schema.json"),
    "formula_registry": (
        export_formula_registry_schema,
        "formula_registry.schema.json",
    ),
    "report_export": (export_report_export_schema, "report_export.schema.json"),
    "recompute": (export_recompute_schema, "recompute.schema.json"),
}
#: Stage-7 contracts are registered separately so the legacy registries and
#: their ``all`` behaviour/ids stay stable.
STAGE7_SCHEMA_REGISTRY: dict[str, tuple[object, str]] = {
    "benchmark_provenance": (
        export_benchmark_provenance_schema,
        "benchmark_provenance.schema.json",
    ),
}
ALL_SCHEMA_REGISTRY: dict[str, tuple[object, str]] = {
    **SCHEMA_REGISTRY,
    **STAGE5_SCHEMA_REGISTRY,
    **STAGE6_SCHEMA_REGISTRY,
    **STAGE7_SCHEMA_REGISTRY,
}
#: Legacy stage-1..4 contract names (stable; used by existing export tests).
CONTRACT_NAMES: tuple[str, ...] = tuple(SCHEMA_REGISTRY)
#: Every contract name accepted by :func:`export_contract` / ``--contract``.
ALL_CONTRACT_NAMES: tuple[str, ...] = tuple(ALL_SCHEMA_REGISTRY)
DEFAULT_CONTRACT = "company_profile"
DEFAULT_OUTPUT = CONTRACTS_DIR / SCHEMA_REGISTRY[DEFAULT_CONTRACT][1]


def render_schema(schema: dict | None = None) -> str:
    """Serialise the exported schema deterministically (UTF-8, LF, 2-space indent)."""
    if schema is None:
        schema = export_company_profile_schema()
    return json.dumps(schema, ensure_ascii=False, indent=2) + "\n"


def write_schema(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def export_contract(name: str) -> dict:
    """Return the exported schema dict for a registered contract name."""
    if name not in ALL_SCHEMA_REGISTRY:
        raise KeyError(
            f"unknown contract {name!r}; expected one of {ALL_CONTRACT_NAMES}"
        )
    exporter, _filename = ALL_SCHEMA_REGISTRY[name]
    return exporter()  # type: ignore[operator]


def render_contract(name: str) -> str:
    """Serialise one registered contract deterministically."""
    return render_schema(export_contract(name))


def default_output_for(name: str) -> Path:
    if name not in ALL_SCHEMA_REGISTRY:
        raise KeyError(
            f"unknown contract {name!r}; expected one of {ALL_CONTRACT_NAMES}"
        )
    return CONTRACTS_DIR / ALL_SCHEMA_REGISTRY[name][1]


def _sync_one(name: str, output: Path, *, check: bool) -> bool:
    """Write or verify one schema file.  Returns True on success."""
    text = render_contract(name)
    if check:
        if not output.exists():
            print(
                f"MISSING {output}: run 'python scripts/export_contracts.py "
                f"--contract {name}'",
                file=sys.stderr,
            )
            return False
        current = output.read_text(encoding="utf-8")
        if current != text:
            print(
                f"DRIFT {output}: generated schema differs from the Pydantic models; "
                f"run 'python scripts/export_contracts.py --contract {name}'",
                file=sys.stderr,
            )
            return False
        print(f"OK {output}: matches runtime Pydantic models")
        return True
    write_schema(output, text)
    print(f"WROTE {output}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="only compare the generated schema with the checked-in file; do not write",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "schema output path for a single contract "
            "(default: contracts/<contract>.schema.json); cannot be combined "
            "with --contract all"
        ),
    )
    parser.add_argument(
        "--contract",
        choices=(*ALL_CONTRACT_NAMES, "all"),
        default=DEFAULT_CONTRACT,
        help=(
            "which contract schema to export (default: company_profile; "
            "'all' processes every registered contract)"
        ),
    )
    args = parser.parse_args(argv)

    if args.contract == "all":
        if args.output is not None:
            parser.error("--output cannot be combined with --contract all")
        ok = True
        for name in ALL_CONTRACT_NAMES:
            ok = _sync_one(name, default_output_for(name), check=args.check) and ok
        return 0 if ok else 1

    output = args.output if args.output is not None else default_output_for(args.contract)
    return 0 if _sync_one(args.contract, output, check=args.check) else 1


if __name__ == "__main__":
    raise SystemExit(main())
