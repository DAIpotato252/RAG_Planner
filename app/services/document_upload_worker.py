"""Isolated child entry point for local document upload analysis.

The upload service spawns a fresh Python process with this module as the
target so a malformed document or a parser defect can never take down the API
process and the overall upload timeout can be enforced by terminating the
child.  Only the offline analyzer package is invoked; this module performs no
network access, does not read the caller's environment for credentials and
writes nothing except the analyzer's own stderr into the temporary work
directory.  It is deliberately tiny and safe to import under the ``spawn``
start method on Windows.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path


def run_analyzer(argv: list[str], stderr_path: str) -> None:
    """Run the analyzer CLI with stdout discarded and stderr redirected.

    Exit status mirrors the analyzer CLI's return code (0/1/2/3).  The parent
    only parses this stderr for a safe error code; it is never logged raw or
    returned to a client.
    """
    from tools.analyze_documents import main as analyzer_main

    try:
        with Path(stderr_path).open("w", encoding="utf-8") as stderr_handle, \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(stderr_handle):
            code = analyzer_main(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except BaseException:  # noqa: BLE001 - surface as a failed child, never text
        code = 1
    # ``sys.exit`` gives the parent a reliable process exit code; spawn does
    # not otherwise propagate the worker's return value.
    raise SystemExit(int(code) if isinstance(code, int) else 1)
