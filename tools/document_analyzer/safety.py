"""Read-only safety helpers: link/reparse detection, time budget, bounds."""

from __future__ import annotations

import os
import stat
import time
from typing import Any

from .errors import FileFailure


_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def lstat_or_none(path: str | os.PathLike[str]) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except OSError:
        return None


def is_link_or_junction(path: str | os.PathLike[str]) -> bool:
    """Return True for symlinks and Windows reparse points (junctions, mounts).

    On POSIX, mount points are handled by :func:`is_mount_point`.  Windows
    reparse points (including cloud placeholders) are never followed by the
    discovery walk; treating all of them as links is the conservative choice.
    """
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(st, "st_file_attributes", 0)
    if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return False


def is_mount_point(path: str | os.PathLike[str]) -> bool:
    try:
        return os.path.ismount(path)
    except OSError:
        return False


class TimeoutGuard:
    """Cooperative per-file parse budget measured with a monotonic clock.

    Pure-standard-library code cannot safely pre-empt arbitrary parsing, so
    parsers call :meth:`check` inside their loops.  Exceeding the budget raises
    ``FileFailure('parse_timeout', ...)``; the file is recorded as failed and
    never as zero content.
    """

    __slots__ = ("_deadline", "_seconds", "triggered")

    def __init__(self, seconds: float) -> None:
        self._seconds = float(seconds)
        # 0 means "no timeout configured" (cooperative checks only).
        self._deadline = (
            time.monotonic() + self._seconds if self._seconds > 0 else None
        )
        self.triggered = False

    def check(self) -> None:
        if self._deadline is not None and time.monotonic() > self._deadline:
            self.triggered = True
            raise FileFailure("parse_timeout", "parse_timeout")

    @property
    def expired(self) -> bool:
        return self._deadline is not None and time.monotonic() > self._deadline


def bounded_int(value: Any, *, minimum: int = 0, maximum: int = 10**12) -> int:
    """Clamp an integer statistic to the contract's Count range."""

    try:
        number = int(value)
    except (TypeError, ValueError):
        number = minimum
    return max(minimum, min(maximum, number))


def round4(value: float) -> float:
    return round(float(value), 4)
