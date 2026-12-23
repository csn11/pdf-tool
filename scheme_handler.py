from __future__ import annotations

import logging
import mimetypes
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject
from PySide6.QtWebEngineCore import (
    QWebEngineUrlRequestJob,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)

logger = logging.getLogger(__name__)

SCHEME_NAME = b"pdftool"
SCHEME_HOST = "pdftool"

MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".wasm": "application/wasm",
    ".bcmap": "application/octet-stream",
    ".ftl": "text/plain; charset=utf-8",
    ".pfb": "application/octet-stream",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
    ".icc": "application/octet-stream",
}


def register_scheme() -> None:
    scheme = QWebEngineUrlScheme(SCHEME_NAME)
    scheme.setFlags(
        QWebEngineUrlScheme.Flag.SecureScheme
        | QWebEngineUrlScheme.Flag.LocalScheme
        | QWebEngineUrlScheme.Flag.LocalAccessAllowed
    )
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    QWebEngineUrlScheme.registerScheme(scheme)


def build_site_url(path: str = "/index.html") -> str:
    if not path.startswith("/"):
        path = "/" + path
    return f"{SCHEME_HOST}://local{path}"


def _resolve_mime(suffix: str) -> str:
    override = MIME_OVERRIDES.get(suffix.lower())
    if override is not None:
        return override
    guessed, _ = mimetypes.guess_type(f"file{suffix}")
    return guessed or "application/octet-stream"


class StaticSchemeHandler(QWebEngineUrlSchemeHandler):
    def __init__(self, site_root: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._site_root = site_root.expanduser().resolve()

    @property
    def site_root(self) -> Path:
        return self._site_root

    def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:  # noqa: N802 - Qt override
        try:
            url = job.requestUrl()
            raw_path = url.path() or "/index.html"
            target = self._safe_target(raw_path)
        except Exception:  # noqa: BLE001 - scheme 回调禁止向上抛异常，否则请求悬挂
            logger.exception("scheme 请求处理异常")
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
            return
        if target is None:
            logger.warning("拒绝越界或非法的 scheme 路径")
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
            return
        if not target.is_file():
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
            return
        try:
            data = QByteArray(target.read_bytes())
        except OSError:
            logger.exception("scheme 读取文件失败：%s", target)
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
            return
        buffer = QBuffer(job)
        buffer.setData(data)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        mime = _resolve_mime(target.suffix)
        job.reply(QByteArray(mime.encode("ascii")), buffer)

    def _safe_target(self, raw_path: str) -> Path | None:
        candidate = (self._site_root / raw_path.lstrip("/")).resolve()
        try:
            candidate.relative_to(self._site_root)
        except ValueError:
            return None
        if candidate.is_dir():
            candidate = candidate / "index.html"
        return candidate
