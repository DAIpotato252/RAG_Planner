"""Export (or verify) the public JSON Schemas from the runtime Pydantic models.

The schema is generated from the single source of truth
(``app.schemas.company_profile.CompanyProfile``, ``app.schemas.recommendation``
and ``app.schemas.report``) - never maintained by hand.

Usage:
    python scripts/export_contracts.py          # (re)generate contracts/company_profile.schema.json
    python scripts/export_contracts.py --check  # verify the checked-in file matches, exit 1 otherwise
    python scripts/export_contracts.py --contract all            # regenerate all contracts
    python scripts/export_contracts.py --contract all --check    # verify all contracts
    python scripts/export_contracts.py --contract report --check # verify one contract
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
from app.schemas.recommendation import (  # noqa: E402
    export_recommendation_schema,
)
from app.schemas.report import export_report_schema  # noqa: E402

CONTRACTS_DIR = ROOT / "contracts"

#: name -> (exporter, default filename).  The order is stable for ``--contract all``.
SCHEMA_REGISTRY: dict[str, tuple[object, str]] = {
    "company_profile": (export_company_profile_schema, "company_profile.schema.json"),
    "recommendation": (export_recommendation_schema, "recommendation.schema.json"),
    "report": (export_report_schema, "report.schema.json"),
}
CONTRACT_NAMES: tuple[str, ...] = tuple(SCHEMA_REGISTRY)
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
    if name not in SCHEMA_REGISTRY:
        raise KeyError(f"unknown contract {name!r}; expected one of {CONTRACT_NAMES}")
    exporter, _filename = SCHEMA_REGISTRY[name]
    return exporter()  # type: ignore[operator]


def render_contract(name: str) -> str:
    """Serialise one registered contract deterministically."""
    return render_schema(export_contract(name))


def default_output_for(name: str) -> Path:
    return CONTRACTS_DIR / SCHEMA_REGISTRY[name][1]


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
        choices=(*CONTRACT_NAMES, "all"),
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
        for name in CONTRACT_NAMES:
            ok = _sync_one(name, default_output_for(name), check=args.check) and ok
        return 0 if ok else 1

    output = args.output if args.output is not None else default_output_for(args.contract)
    return 0 if _sync_one(args.contract, output, check=args.check) else 1


if __name__ == "__main__":
    raise SystemExit(main())
