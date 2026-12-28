from __future__ import annotations

from pathlib import Path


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
