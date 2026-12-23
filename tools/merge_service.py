from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

logger = logging.getLogger(__name__)


class MergeError(Exception):
    """Raised when PDF files cannot be merged."""


def validate_sources(sources: list[Path]) -> list[Path]:
    if len(sources) < 2:
        raise MergeError("at least two PDF files are required")
    resolved: list[Path] = []
    for source in sources:
        path = source.expanduser().resolve()
        if not path.is_file():
            raise MergeError(f"file not found: {source}")
        if path.suffix.lower() != ".pdf":
            raise MergeError(f"not a PDF file: {source}")
        resolved.append(path)
    return resolved


def merge_pdfs(sources: list[Path], target: Path) -> None:
    valid_sources = validate_sources(sources)
    writer = PdfWriter()
    try:
        for source in valid_sources:
            reader = PdfReader(str(source))
            writer.append(reader)
    except (PyPdfError, OSError) as exc:
        raise MergeError(f"failed to read PDF: {exc}") from exc

    target = target.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            writer.write(handle)
        os.replace(tmp_path, target)
    except (OSError, PyPdfError) as exc:
        tmp_path.unlink(missing_ok=True)
        raise MergeError(f"failed to write merged PDF: {exc}") from exc
    finally:
        writer.close()
