from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from tools.common import EncryptedPdfError, SplitError, parse_ranges, unique_target

logger = logging.getLogger(__name__)

SPLIT_DIR_NAME = "split"


def normalize_source(source: Path) -> Path:
    path = source.expanduser().resolve()
    if not path.is_file():
        raise SplitError(f"file not found: {source}")
    if path.suffix.lower() != ".pdf":
        raise SplitError(f"not a PDF file: {source}")
    return path


def probe_page_count(source: Path, password: str = "") -> int:
    path = normalize_source(source)
    try:
        reader = PdfReader(str(path))
    except (PyPdfError, OSError) as exc:
        raise SplitError(f"failed to read PDF: {exc}") from exc
    if reader.is_encrypted:
        if not password:
            raise EncryptedPdfError(f"PDF is encrypted, password required: {source}")
        try:
            if reader.decrypt(password) == 0:
                raise EncryptedPdfError(f"PDF password is incorrect: {source}")
        except PyPdfError as exc:
            raise EncryptedPdfError(f"failed to decrypt PDF: {exc}") from exc
    try:
        return len(reader.pages)
    except (PyPdfError, OSError) as exc:
        raise SplitError(f"failed to read PDF: {exc}") from exc


def output_dir_for(source: Path) -> Path:
    return normalize_source(source).parent / SPLIT_DIR_NAME


_SIZE_UNITS = {
    "kb": 1024,
    "mb": 1024 * 1024,
    "gb": 1024 * 1024 * 1024,
}


def parse_size(text: str) -> int:
    """Parse a human size like "500KB", "2MB" or "800" into a byte count.

    A bare number without a unit is interpreted as kilobytes.
    """
    raw = (text or "").strip().lower().replace(" ", "")
    if not raw:
        raise SplitError("size is empty")
    unit_bytes = 1024
    number_text = raw
    for unit, factor in _SIZE_UNITS.items():
        if raw.endswith(unit):
            unit_bytes = factor
            number_text = raw[: -len(unit)]
            break
    try:
        value = float(number_text)
    except ValueError as exc:
        raise SplitError(f"invalid size: {text}") from exc
    if value <= 0:
        raise SplitError("size must be greater than 0")
    result = int(value * unit_bytes)
    if result < 1:
        raise SplitError("size must be greater than 0")
    return result


def build_jobs(
    mode: str,
    page_count: int,
    chunk_size: int = 0,
    ranges_text: str = "",
) -> list[tuple[int, int]]:
    if page_count < 1:
        raise SplitError("PDF has no pages")
    if mode == "chunks":
        return _build_chunk_jobs(page_count, chunk_size)
    if mode == "multi":
        return _build_range_jobs(page_count, ranges_text)
    raise SplitError(f"unknown split mode: {mode}")


def _build_chunk_jobs(page_count: int, chunk_size: int) -> list[tuple[int, int]]:
    if chunk_size < 1:
        raise SplitError("chunk size must be at least 1")
    jobs: list[tuple[int, int]] = []
    for start in range(1, page_count + 1, chunk_size):
        end = min(start + chunk_size - 1, page_count)
        jobs.append((start, end))
    return jobs


def _build_range_jobs(page_count: int, ranges_text: str) -> list[tuple[int, int]]:
    segments = parse_ranges(ranges_text)
    for start, end in segments:
        _check_range(start, end, page_count)
    return segments


def _check_range(start: int, end: int, page_count: int) -> None:
    if start < 1 or end < 1:
        raise SplitError("page number must be at least 1")
    if start > end:
        raise SplitError("start page must not exceed end page")
    if end > page_count:
        raise SplitError(f"page number must not exceed {page_count}")


def _job_name(stem: str, start: int, end: int) -> str:
    if start == end:
        return f"{stem}_p{start}.pdf"
    return f"{stem}_p{start}-{end}.pdf"


def _build_writer(reader: PdfReader, start: int, end: int) -> PdfWriter:
    writer = PdfWriter()
    for page_index in range(start - 1, end):
        writer.add_page(reader.pages[page_index])
    return writer


def _write_range(reader: PdfReader, start: int, end: int, target: Path) -> None:
    writer = _build_writer(reader, start, end)
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                writer.write(handle)
            os.replace(tmp_path, target)
        except (OSError, PyPdfError) as exc:
            tmp_path.unlink(missing_ok=True)
            raise SplitError(f"failed to write split PDF: {exc}") from exc
    finally:
        writer.close()


def _measure_range(reader: PdfReader, start: int, end: int, temp_dir: Path) -> int:
    writer = _build_writer(reader, start, end)
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(temp_dir), suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                writer.write(handle)
            return tmp_path.stat().st_size
        finally:
            tmp_path.unlink(missing_ok=True)
    finally:
        writer.close()


def split_pdf(
    source: Path,
    jobs: list[tuple[int, int]],
    progress: Callable[[int, int], None] | None = None,
) -> list[Path]:
    path = normalize_source(source)
    try:
        reader = PdfReader(str(path))
    except (PyPdfError, OSError) as exc:
        raise SplitError(f"failed to read PDF: {exc}") from exc
    page_count = len(reader.pages)
    directory = path.parent / SPLIT_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)

    total = len(jobs)
    outputs: list[Path] = []
    for index, (start, end) in enumerate(jobs, start=1):
        _check_range(start, end, page_count)
        target = unique_target(directory, _job_name(path.stem, start, end))
        _write_range(reader, start, end, target)
        outputs.append(target)
        if progress is not None:
            progress(index, total)
    return outputs


def _max_pages_within(
    reader: PdfReader, start: int, remaining: int, max_bytes: int, temp_dir: Path
) -> int:
    """Return the largest k in [1, remaining] whose output size <= max_bytes.

    Assumes output size grows (weakly) with page count; a final measurement
    guards against non-monotonic cases by shrinking until it fits.
    """
    low, high = 1, remaining
    best = 0
    while low <= high:
        mid = (low + high) // 2
        size = _measure_range(reader, start, start + mid - 1, temp_dir)
        if size <= max_bytes:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    while best > 1 and _measure_range(reader, start, start + best - 1, temp_dir) > max_bytes:
        best -= 1
    return best


def split_pdf_by_size(
    source: Path,
    max_bytes: int,
    progress: Callable[[int, int], None] | None = None,
) -> list[Path]:
    if max_bytes < 1:
        raise SplitError("size must be greater than 0")
    path = normalize_source(source)
    try:
        reader = PdfReader(str(path))
    except (PyPdfError, OSError) as exc:
        raise SplitError(f"failed to read PDF: {exc}") from exc
    page_count = len(reader.pages)
    if page_count < 1:
        raise SplitError("PDF has no pages")
    directory = path.parent / SPLIT_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)

    outputs: list[Path] = []
    start = 1
    while start <= page_count:
        remaining = page_count - start + 1
        if _measure_range(reader, start, start, directory) > max_bytes:
            chunk = 1
        else:
            chunk = _max_pages_within(reader, start, remaining, max_bytes, directory)
        end = start + chunk - 1
        target = unique_target(directory, _job_name(path.stem, start, end))
        _write_range(reader, start, end, target)
        outputs.append(target)
        if progress is not None:
            progress(end, page_count)
        start = end + 1
    return outputs
