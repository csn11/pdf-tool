from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from tools.merge_service import MergeError, merge_pdfs


def _make_pdf(path: Path, pages: int) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as handle:
        writer.write(handle)


def test_merge_preserves_order_and_pages(tmp_path: Path) -> None:
    first = tmp_path / "a.pdf"
    second = tmp_path / "b.pdf"
    _make_pdf(first, 2)
    _make_pdf(second, 3)
    target = tmp_path / "out.pdf"
    merge_pdfs([first, second], target)
    assert len(PdfReader(str(target)).pages) == 5


def test_merge_requires_two_sources(tmp_path: Path) -> None:
    first = tmp_path / "a.pdf"
    _make_pdf(first, 1)
    with pytest.raises(MergeError):
        merge_pdfs([first], tmp_path / "out.pdf")


def test_merge_rejects_non_pdf(tmp_path: Path) -> None:
    not_pdf = tmp_path / "a.txt"
    not_pdf.write_text("hello")
    other = tmp_path / "b.pdf"
    _make_pdf(other, 1)
    with pytest.raises(MergeError):
        merge_pdfs([not_pdf, other], tmp_path / "out.pdf")
