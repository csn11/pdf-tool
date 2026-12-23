from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QSizeF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import QWidget

logger = logging.getLogger(__name__)


def resolve_print_source(source: str | Path, site_root: Path | None = None) -> Path | None:
    """Normalize a PDF reference into an existing local file path.

    The viewer hands over either a plain filesystem path or a site-relative
    URL such as ``/.preview/<name>.pdf``. Site-relative URLs are mapped back
    onto ``site_root`` so the preview copy staged for PDF.js can be printed
    without modifying the viewer.
    """

    raw = str(source).strip()
    if not raw:
        return None
    if raw.startswith("/") and site_root is not None:
        candidate = (site_root / raw.lstrip("/")).resolve()
        try:
            candidate.relative_to(site_root.resolve())
        except ValueError:
            logger.warning("拒绝越界预览路径：%s", raw)
            return None
        return candidate if candidate.is_file() else None
    try:
        candidate = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        logger.warning("打印路径规范化失败：%s", raw)
        return None
    return candidate if candidate.is_file() else None


def print_pdf(source: str | Path, parent: QWidget | None = None) -> str:
    """Print a PDF file through Qt's own renderer.

    Qt WebEngine does not wire up Chromium's print pipeline, and calling
    ``window.print()`` inside an embedded page crashes the process. Printing is
    therefore rasterized here with ``QPdfDocument`` and drawn onto a
    ``QPrinter`` obtained from the system print dialog.

    Returns one of ``"printed"``, ``"cancelled"`` or ``"failed"``.
    """

    path = Path(source)
    if not path.is_file():
        logger.warning("打印失败：文件不存在 %s", path)
        return "failed"

    document = QPdfDocument()
    document.load(str(path))
    if document.status() != QPdfDocument.Status.Ready or document.pageCount() <= 0:
        logger.warning("打印失败：无法加载 PDF %s", path)
        return "failed"

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setDocName(path.name)
    dialog = QPrintDialog(printer, parent)
    dialog.setOption(QPrintDialog.PrintDialogOption.PrintToFile, True)
    try:
        accepted = dialog.exec() == QPrintDialog.DialogCode.Accepted
    except (RuntimeError, TypeError):
        logger.exception("打印对话框异常")
        return "failed"
    if not accepted:
        logger.info("用户取消打印：%s", path)
        return "cancelled"

    try:
        _render_to_printer(document, printer)
    except (RuntimeError, ValueError):
        logger.exception("打印渲染失败：%s", path)
        return "failed"
    logger.info("已打印 PDF：%s", path)
    return "printed"


def _render_to_printer(document: QPdfDocument, printer: QPrinter) -> None:
    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError("cannot start printer painter")
    try:
        page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
        page_count = document.pageCount()
        for index in range(page_count):
            if index > 0:
                printer.newPage()
            point_size = document.pagePointSize(index)
            if point_size.width() <= 0 or point_size.height() <= 0:
                continue
            scale = min(
                page_rect.width() / point_size.width(),
                page_rect.height() / point_size.height(),
            )
            target = QSizeF(point_size.width() * scale, point_size.height() * scale)
            image: QImage = document.render(index, target.toSize())
            if image.isNull():
                continue
            painter.drawImage(page_rect.topLeft(), image)
    finally:
        painter.end()
