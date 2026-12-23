from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from tools.delete_service import DeleteError, delete_pages, output_path_for


def _make_pdf(path: Path, pages: int) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as handle:
        writer.write(handle)


def test_output_path_uses_d_suffix(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    target = output_path_for(source)
    assert target.name == "doc_D.pdf"
    assert target.parent == tmp_path


def test_delete_pages_removes_ranges_and_keeps_rest(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 10)
    target = delete_pages(source, "2-4,5-7,8-8,9")
    assert target.exists()
    assert target.name == "doc_D.pdf"
    remaining = len(PdfReader(str(target)).pages)
    assert remaining == 2


def test_delete_pages_single_page(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 5)
    target = delete_pages(source, "3")
    assert len(PdfReader(str(target)).pages) == 4


def test_delete_pages_rejects_all_pages(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    with pytest.raises(DeleteError):
        delete_pages(source, "1-3")


def test_delete_pages_rejects_out_of_range(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    with pytest.raises(DeleteError):
        delete_pages(source, "1-99")


def test_delete_pages_rejects_invalid_range(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    with pytest.raises(DeleteError):
        delete_pages(source, "5-2")


def test_delete_pages_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(DeleteError):
        delete_pages(tmp_path / "missing.pdf", "1")


def test_delete_pages_avoids_overwrite_with_suffix(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 10)
    first = delete_pages(source, "2-4")
    assert first.name == "doc_D.pdf"
    second = delete_pages(source, "2-4")
    assert second.name == "doc_D_1.pdf"
    assert first.exists() and second.exists()
    third = delete_pages(source, "2-4")
    assert third.name == "doc_D_2.pdf"
