from __future__ import annotations

import io
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from tools.crypto_service import (
    CryptoError,
    PasswordIncorrectError,
    decrypt_to_file,
    encrypt_in_place,
    probe_encryption,
    reencrypt_bytes,
    remove_password_in_place,
    verify_password,
)


def _make_pdf(path: Path, pages: int, password: str | None = None) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password is not None:
        writer.encrypt(password)
    with path.open("wb") as handle:
        writer.write(handle)


def _make_pdf_bytes(pages: int, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password is not None:
        writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_probe_encryption_false_for_plain(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, 2)
    assert probe_encryption(source) is False


def test_probe_encryption_true_for_encrypted(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 2, password="secret")
    assert probe_encryption(source) is True


def test_decrypt_to_file_with_correct_password(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 3, password="secret")
    dest = tmp_path / "dec.pdf"
    result = decrypt_to_file(source, dest, "secret")
    assert result == dest
    reader = PdfReader(str(dest))
    assert reader.get_num_pages() == 3
    assert reader.is_encrypted is False


def test_decrypt_to_file_wrong_password(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 1, password="secret")
    with pytest.raises(PasswordIncorrectError):
        decrypt_to_file(source, tmp_path / "bad.pdf", "wrong")


def test_decrypt_to_file_plain_copies(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, 2)
    dest = tmp_path / "copy.pdf"
    result = decrypt_to_file(source, dest, "ignored")
    assert result == dest
    assert PdfReader(str(dest)).get_num_pages() == 2


def test_probe_encryption_invalid_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_text("not a pdf")
    with pytest.raises(CryptoError):
        probe_encryption(bad)


def test_verify_password_correct(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 2, password="secret")
    assert verify_password(source, "secret") is True


def test_verify_password_wrong(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 2, password="secret")
    assert verify_password(source, "wrong") is False


def test_verify_password_plain_returns_true(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, 1)
    assert verify_password(source, "") is True


def test_reencrypt_bytes_roundtrip() -> None:
    data = _make_pdf_bytes(3)
    encrypted = reencrypt_bytes(data, "pw123")
    reader = PdfReader(io.BytesIO(encrypted))
    assert reader.is_encrypted is True
    assert reader.decrypt("pw123") != 0
    assert reader.get_num_pages() == 3


def test_reencrypt_bytes_wrong_original_password() -> None:
    data = _make_pdf_bytes(1, password="orig")
    with pytest.raises(PasswordIncorrectError):
        reencrypt_bytes(data, "wrong")


def test_reencrypt_bytes_requires_password() -> None:
    with pytest.raises(CryptoError):
        reencrypt_bytes(_make_pdf_bytes(1), "")


def test_encrypt_in_place_sets_password(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, 2)
    encrypt_in_place(source, "newpw")
    reader = PdfReader(str(source))
    assert reader.is_encrypted is True
    assert reader.decrypt("newpw") != 0
    assert reader.get_num_pages() == 2


def test_encrypt_in_place_rejects_empty_password(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, 1)
    with pytest.raises(CryptoError):
        encrypt_in_place(source, "")


def test_encrypt_in_place_rejects_already_encrypted(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 1, password="secret")
    with pytest.raises(CryptoError):
        encrypt_in_place(source, "other")


def test_remove_password_in_place_decrypts(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 3, password="secret")
    remove_password_in_place(source, "secret")
    reader = PdfReader(str(source))
    assert reader.is_encrypted is False
    assert reader.get_num_pages() == 3


def test_remove_password_in_place_wrong_password(tmp_path: Path) -> None:
    source = tmp_path / "enc.pdf"
    _make_pdf(source, 1, password="secret")
    with pytest.raises(PasswordIncorrectError):
        remove_password_in_place(source, "wrong")


def test_remove_password_in_place_noop_when_plain(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, 1)
    remove_password_in_place(source, "anything")
    assert PdfReader(str(source)).is_encrypted is False
    assert PdfReader(str(source)).get_num_pages() == 1
