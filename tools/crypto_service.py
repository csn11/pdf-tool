from __future__ import annotations

import io
import shutil
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import (
    DependencyError,
    EmptyFileError,
    FileNotDecryptedError,
    PdfReadError,
    WrongPasswordError,
)

from file_manager import save_pdf_bytes
from tools.common import unique_target


class CryptoError(Exception):
    pass


class PasswordRequiredError(CryptoError):
    pass


class PasswordIncorrectError(CryptoError):
    pass


def probe_encryption(source: Path) -> bool:
    try:
        reader = PdfReader(source)
    except (PdfReadError, EmptyFileError) as exc:
        raise CryptoError(f"无法读取 PDF：{exc}") from exc
    return reader.is_encrypted


def decrypt_to_file(source: Path, dest: Path, password: str) -> Path:
    source = source.resolve()
    try:
        reader = PdfReader(source)
    except (PdfReadError, EmptyFileError) as exc:
        raise CryptoError(f"无法读取 PDF：{exc}") from exc
    if not reader.is_encrypted:
        shutil.copyfile(source, dest)
        return dest
    try:
        result = reader.decrypt(password)
    except WrongPasswordError as exc:
        raise PasswordIncorrectError("密码错误") from exc
    except DependencyError as exc:
        raise CryptoError(f"缺少解密依赖：{exc}") from exc
    if result == 0:
        raise PasswordIncorrectError("密码错误")

    writer = PdfWriter()
    try:
        for page in reader.pages:
            writer.add_page(page)
    except FileNotDecryptedError as exc:
        raise PasswordIncorrectError("密码错误") from exc

    if source == dest:
        dest = unique_target(dest.parent, dest.name)
    with dest.open("wb") as stream:
        writer.write(stream)
    return dest


def verify_password(source: Path, password: str) -> bool:
    try:
        reader = PdfReader(str(source.resolve()))
    except (PdfReadError, EmptyFileError) as exc:
        raise CryptoError(f"无法读取 PDF：{exc}") from exc
    if not reader.is_encrypted:
        return True
    try:
        result = reader.decrypt(password)
    except WrongPasswordError:
        return False
    except DependencyError as exc:
        raise CryptoError(f"缺少解密依赖：{exc}") from exc
    return result != 0


def reencrypt_bytes(data: bytes, password: str) -> bytes:
    if not password:
        raise CryptoError("保存加密文件需要提供密码")
    try:
        reader = PdfReader(io.BytesIO(data))
    except (PdfReadError, EmptyFileError) as exc:
        raise CryptoError(f"无法解析待加密 PDF：{exc}") from exc
    if reader.is_encrypted:
        try:
            if reader.decrypt(password) == 0:
                raise PasswordIncorrectError("密码错误")
        except WrongPasswordError as exc:
            raise PasswordIncorrectError("密码错误") from exc
    writer = PdfWriter()
    try:
        for page in reader.pages:
            writer.add_page(page)
    except FileNotDecryptedError as exc:
        raise PasswordIncorrectError("密码错误") from exc
    try:
        writer.encrypt(password)
    except DependencyError as exc:
        raise CryptoError(f"缺少加密依赖：{exc}") from exc
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def remove_password_in_place(source: Path, password: str) -> None:
    source = source.resolve()
    try:
        reader = PdfReader(str(source))
    except (PdfReadError, EmptyFileError) as exc:
        raise CryptoError(f"无法读取 PDF：{exc}") from exc
    if not reader.is_encrypted:
        return
    try:
        result = reader.decrypt(password)
    except WrongPasswordError as exc:
        raise PasswordIncorrectError("密码错误") from exc
    except DependencyError as exc:
        raise CryptoError(f"缺少解密依赖：{exc}") from exc
    if result == 0:
        raise PasswordIncorrectError("密码错误")

    writer = PdfWriter()
    try:
        for page in reader.pages:
            writer.add_page(page)
    except FileNotDecryptedError as exc:
        raise PasswordIncorrectError("密码错误") from exc
    if len(writer.pages) == 0:
        raise CryptoError("文档没有可保存的页面")

    buffer = io.BytesIO()
    writer.write(buffer)
    save_pdf_bytes(source, buffer.getvalue())


def encrypt_in_place(source: Path, password: str) -> None:
    if not password:
        raise CryptoError("加密密码不能为空")
    source = source.resolve()
    try:
        reader = PdfReader(str(source))
    except (PdfReadError, EmptyFileError) as exc:
        raise CryptoError(f"无法读取 PDF：{exc}") from exc
    if reader.is_encrypted:
        raise CryptoError("文档已加密，请先清除密码")
    writer = PdfWriter()
    try:
        for page in reader.pages:
            writer.add_page(page)
    except FileNotDecryptedError as exc:
        raise CryptoError(f"无法读取页面：{exc}") from exc
    if len(writer.pages) == 0:
        raise CryptoError("文档没有可保存的页面")
    try:
        writer.encrypt(password)
    except DependencyError as exc:
        raise CryptoError(f"缺少加密依赖：{exc}") from exc
    buffer = io.BytesIO()
    writer.write(buffer)
    save_pdf_bytes(source, buffer.getvalue())
