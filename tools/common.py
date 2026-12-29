from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO


class SplitError(Exception):
    """Raised when a page range expression is invalid or cannot be applied."""


class EncryptedPdfError(SplitError):
    """Raised when an encrypted PDF needs a valid password before it can be read."""


def parse_ranges(ranges_text: str) -> list[tuple[int, int]]:
    """Parse a range expression like "2-4,5-7,8-8,9" into page intervals.

    Each segment is either "a-b" or a single page "a" (meaning "a-a").
    Empty or malformed input raises SplitError with a stable message.
    """
    text = (ranges_text or "").strip()
    if not text:
        raise SplitError("range expression is empty")
    result: list[tuple[int, int]] = []
    for raw in text.split(","):
        segment = raw.strip()
        if not segment:
            raise SplitError(f"invalid range segment: {raw!r}")
        if "-" in segment:
            parts = segment.split("-")
            if len(parts) != 2:
                raise SplitError(f"invalid range segment: {segment}")
            start_text, end_text = parts[0].strip(), parts[1].strip()
            if not start_text.isdigit() or not end_text.isdigit():
                raise SplitError(f"invalid range segment: {segment}")
            start, end = int(start_text), int(end_text)
        else:
            if not segment.isdigit():
                raise SplitError(f"invalid range segment: {segment}")
            start = end = int(segment)
        if start < 1 or end < 1:
            raise SplitError("page number must be at least 1")
        if start > end:
            raise SplitError(f"start page must not exceed end page: {segment}")
        result.append((start, end))
    return result


def unique_target(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    index = 1
    while True:
        alternative = directory / f"{stem}_{index}{suffix}"
        if not alternative.exists():
            return alternative
        index += 1


def atomic_write(target: Path, write: Callable[[BinaryIO], Any]) -> None:
    """Write ``target`` via a temporary sibling file and ``os.replace``.

    ``write`` receives a binary file handle. The content is fully written to a
    temporary file in the same directory first, then atomically renamed onto
    ``target`` so an interrupted write never leaves a truncated/corrupt target.
    """
    target = target.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with temp_path.open("wb") as handle:
            write(handle)
        os.replace(temp_path, target)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
