from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from tools.common import EncryptedPdfError
from tools.split_service import (
    SplitError,
    build_jobs,
    output_dir_for,
    parse_size,
    probe_page_count,
    split_pdf,
    split_pdf_by_size,
)


def _make_pdf(path: Path, pages: int) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    with path.open("wb") as handle:
        writer.write(handle)


def _make_encrypted_pdf(path: Path, pages: int, password: str) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    writer.encrypt(password)
    with path.open("wb") as handle:
        writer.write(handle)


def test_probe_page_count(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 4)
    assert probe_page_count(source) == 4


def test_probe_page_count_encrypted_with_password(tmp_path: Path) -> None:
    source = tmp_path / "locked.pdf"
    _make_encrypted_pdf(source, 3, "abc123")
    assert probe_page_count(source, "abc123") == 3


def test_probe_page_count_encrypted_without_password(tmp_path: Path) -> None:
    source = tmp_path / "locked.pdf"
    _make_encrypted_pdf(source, 3, "abc123")
    with pytest.raises(EncryptedPdfError):
        probe_page_count(source)


def test_probe_page_count_encrypted_with_wrong_password(tmp_path: Path) -> None:
    source = tmp_path / "locked.pdf"
    _make_encrypted_pdf(source, 3, "abc123")
    with pytest.raises(EncryptedPdfError):
        probe_page_count(source, "wrong")


def test_probe_rejects_non_pdf(tmp_path: Path) -> None:
    not_pdf = tmp_path / "doc.txt"
    not_pdf.write_text("hello")
    with pytest.raises(SplitError):
        probe_page_count(not_pdf)


def test_output_dir_for_uses_split_folder(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 1)
    assert output_dir_for(source) == tmp_path / "split"


def test_build_jobs_rejects_unknown_mode() -> None:
    with pytest.raises(SplitError):
        build_jobs("bogus", 5)


def test_build_jobs_chunks_full_and_remainder() -> None:
    assert build_jobs("chunks", 10, chunk_size=3) == [(1, 3), (4, 6), (7, 9), (10, 10)]
    assert build_jobs("chunks", 6, chunk_size=2) == [(1, 2), (3, 4), (5, 6)]
    assert build_jobs("chunks", 5, chunk_size=5) == [(1, 5)]


def test_build_jobs_chunks_rejects_invalid_size() -> None:
    with pytest.raises(SplitError):
        build_jobs("chunks", 10, chunk_size=0)


def test_build_jobs_multi_ranges() -> None:
    assert build_jobs("multi", 10, ranges_text="2-4,5-7, 8-8, 9") == [
        (2, 4),
        (5, 7),
        (8, 8),
        (9, 9),
    ]


def test_build_jobs_multi_rejects_bad_input() -> None:
    for text in ["", "2-", "-4", "4-2", "a-b", "1,2,,3"]:
        with pytest.raises(SplitError):
            build_jobs("multi", 10, ranges_text=text)
    with pytest.raises(SplitError):
        build_jobs("multi", 5, ranges_text="1-99")


def test_split_chunks_writes_expected_page_counts(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 5)
    outputs = split_pdf(source, build_jobs("chunks", 5, chunk_size=2))
    assert len(outputs) == 3
    counts = [len(PdfReader(str(output)).pages) for output in outputs]
    assert counts == [2, 2, 1]


def test_split_multi_writes_each_range(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 10)
    outputs = split_pdf(source, build_jobs("multi", 10, ranges_text="2-4,5-7,8-8,9"))
    assert len(outputs) == 4
    counts = [len(PdfReader(str(output)).pages) for output in outputs]
    assert counts == [3, 3, 1, 1]


def test_split_avoids_overwriting_existing_output(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 2)
    first = split_pdf(source, build_jobs("chunks", 2, chunk_size=1))
    second = split_pdf(source, build_jobs("chunks", 2, chunk_size=1))
    assert first[0] != second[0]


def test_split_reports_progress(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    calls: list[tuple[int, int]] = []

    def record(done: int, total: int) -> None:
        calls.append((done, total))

    split_pdf(source, build_jobs("chunks", 3, chunk_size=1), progress=record)
    assert calls == [(1, 3), (2, 3), (3, 3)]


def test_parse_size_units() -> None:
    assert parse_size("500KB") == 500 * 1024
    assert parse_size("2mb") == 2 * 1024 * 1024
    assert parse_size("1.5 MB") == int(1.5 * 1024 * 1024)
    assert parse_size("800") == 800 * 1024


def test_parse_size_rejects_invalid() -> None:
    for bad in ("", "abc", "0", "-1KB", "10XB"):
        with pytest.raises(SplitError):
            parse_size(bad)


def test_split_by_size_keeps_each_file_within_limit(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 6)
    single_size = split_pdf(source, build_jobs("multi", 6, ranges_text="1"))[0].stat().st_size
    max_bytes = single_size
    outputs = split_pdf_by_size(source, max_bytes)
    sizes = [output.stat().st_size for output in outputs]
    assert max(sizes) <= max_bytes
    total_pages = sum(len(PdfReader(str(output)).pages) for output in outputs)
    assert total_pages == 6


def test_split_by_size_oversized_single_page_is_still_written(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 3)
    outputs = split_pdf_by_size(source, 1)
    assert len(outputs) == 3
    total_pages = sum(len(PdfReader(str(output)).pages) for output in outputs)
    assert total_pages == 3


def test_split_by_size_reports_page_progress(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _make_pdf(source, 4)
    calls: list[tuple[int, int]] = []

    def record(done: int, total: int) -> None:
        calls.append((done, total))

    split_pdf_by_size(source, 1, progress=record)
    assert calls == [(1, 4), (2, 4), (3, 4), (4, 4)]
