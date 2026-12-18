"""Error types shared by the stage-5 local document analyzer.

The analyzer is a pure-standard-library tool.  Errors carry a fixed,
value-independent machine code plus a short human message; they never include
document content, file names or full filesystem paths.
"""

from __future__ import annotations

from typing import Any


# Machine-readable exit codes of the CLI.
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_SAFETY = 3
EXIT_OUTPUT = 4
EXIT_INTERNAL = 5


class AnalyzerError(Exception):
    """Base class for errors that abort the whole analysis run."""

    exit_code = EXIT_USAGE
    default_code = "analyzer_error"

    def __init__(
        self,
        code: str | None = None,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code or self.default_code
        self.message = message or "Document analysis failed."
        self.details = dict(details or {})
        super().__init__(f"{self.code}: {self.message}")

    def to_summary(self) -> dict[str, Any]:
        return {
            "status": "error",
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            },
        }


class UsageError(AnalyzerError):
    """Invalid arguments, configuration, or input selection."""

    exit_code = EXIT_USAGE
    default_code = "usage_error"


class SafetyError(AnalyzerError):
    """The request would violate a read-only / path-containment safety rule."""

    exit_code = EXIT_SAFETY
    default_code = "safety_error"


class OutputError(AnalyzerError):
    """The profile could not be written safely."""

    exit_code = EXIT_OUTPUT
    default_code = "output_error"


class InternalError(AnalyzerError):
    """An internal invariant failed (bug); no partial profile is emitted."""

    exit_code = EXIT_INTERNAL
    default_code = "internal_error"


class FileFailure(Exception):
    """A selected file could not be analyzed (read_status=failed).

    ``reason`` is one of the contract's FAILED_REASONS; ``code`` is a fixed
    internal diagnostic code that may be aggregated into warnings.
    """

    def __init__(self, reason: str, code: str) -> None:
        self.reason = reason
        self.code = code
        super().__init__(f"{reason}: {code}")


class FileSkip(Exception):
    """A selected file is deliberately skipped (read_status=skipped)."""

    def __init__(self, reason: str, code: str) -> None:
        self.reason = reason
        self.code = code
        super().__init__(f"{reason}: {code}")


FAILED_REASONS = frozenset(
    {"unreadable", "permission_denied", "encrypted", "corrupt", "parse_timeout", "parser_error", "other"}
)
SKIPPED_REASONS = frozenset({"unsupported_format", "too_large", "skipped_by_rule"})
