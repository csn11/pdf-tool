from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from tools.common import SplitError, parse_ranges, unique_target

logger = logging.getLogger(__name__)

DELETE_SUFFIX = "_D"


class DeleteError(Exception):
    """Raised when pages cannot be deleted from a PDF file."""


def normalize_source(source: Path) -> Path:
    path = source.expanduser().resolve()
    if not path.is_file():
        raise DeleteError(f"file not found: {source}")
    if path.suffix.lower() != ".pdf":
        raise DeleteError(f"not a PDF file: {source}")
    return path


def output_path_for(source: Path) -> Path:
    path = normalize_source(source)
    return path.with_name(f"{path.stem}{DELETE_SUFFIX}{path.suffix}")


def _collect_removals(ranges_text: str, page_count: int) -> set[int]:
    if page_count < 1:
        raise DeleteError("PDF has no pages")
    try:
        segments = parse_ranges(ranges_text)
    except SplitError as exc:
        raise DeleteError(str(exc)) from exc
    removals: set[int] = set()
    for start, end in segments:
        if start < 1 or end < 1:
            raise DeleteError("page number must be at least 1")
        if end > page_count:
            raise DeleteError(f"page number must not exceed {page_count}")
        for page in range(start, end + 1):
            removals.add(page)
    return removals


def delete_pages(source: Path, ranges_text: str) -> Path:
    path = normalize_source(source)
    try:
        reader = PdfReader(str(path))
    except (PyPdfError, OSError) as exc:
        raise DeleteError(f"failed to read PDF: {exc}") from exc
    page_count = len(reader.pages)
    removals = _collect_removals(ranges_text, page_count)
    if len(removals) >= page_count:
        raise DeleteError("cannot delete all pages")

    kept: list[int] = [index for index in range(page_count) if (index + 1) not in removals]
    base = output_path_for(path)
    target = unique_target(base.parent, base.name)

    writer = PdfWriter()
    try:
        for index in kept:
            writer.add_page(reader.pages[index])
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                writer.write(handle)
            os.replace(tmp_path, target)
        except (OSError, PyPdfError) as exc:
            tmp_path.unlink(missing_ok=True)
            raise DeleteError(f"failed to write PDF: {exc}") from exc
    finally:
        writer.close()
    return target
