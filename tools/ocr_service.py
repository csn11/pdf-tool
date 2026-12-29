from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pypdfium2 as pdfium
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from tools.common import EncryptedPdfError, atomic_write, unique_target
from tools.pdf_text_layer import InvisibleRun, append_invisible_text_layer

logger = logging.getLogger(__name__)

OCR_DIR_NAME = "ocr"
OUTPUT_SUFFIX = "_OCR"

DEFAULT_DPI = 300
DEFAULT_MIN_CONFIDENCE = 0.5
DEFAULT_MAX_PIXELS = 12_000_000
MIN_DPI = 96

SOURCE_TEXT = "text_layer"
SOURCE_OCR = "ocr"

_PRINTABLE_RATIO_THRESHOLD = 0.6
_MIN_TEXT_CHARS = 3


class OcrError(Exception):
    pass


@dataclass(frozen=True)
class OcrLine:
    page_index: int
    text: str
    box_px: tuple[float, float, float, float]
    confidence: float
    source: str


@dataclass
class PageResult:
    page_index: int
    lines: list[OcrLine] = field(default_factory=list)
    used_ocr: bool = False

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


def printable_ratio(text: str) -> float:
    good = 0
    total = 0
    for ch in text:
        if ch.isspace():
            continue
        total += 1
        code = ord(ch)
        if 0x20 <= code <= 0x7E:
            good += 1
        elif 0x4E00 <= code <= 0x9FFF:
            good += 1
        elif 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFFEF:
            good += 1
    if total == 0:
        return 0.0
    return good / total


def has_usable_text(text: str) -> bool:
    stripped = "".join(ch for ch in text if not ch.isspace())
    if len(stripped) < _MIN_TEXT_CHARS:
        return False
    return printable_ratio(text) >= _PRINTABLE_RATIO_THRESHOLD


def extract_text_layer(page: PageObject) -> str:
    try:
        return page.extract_text() or ""
    except (PyPdfError, KeyError, ValueError) as exc:
        logger.debug("文本层提取失败：%s", exc)
        return ""


def page_rotation(page: PageObject) -> int:
    raw = page.get("/Rotate")
    if raw is None:
        return 0
    try:
        value = int(float(raw.get_object() if hasattr(raw, "get_object") else raw))
    except (TypeError, ValueError):
        return 0
    normalized = value % 360
    if normalized < 0:
        normalized += 360
    return normalized if normalized in (0, 90, 180, 270) else 0


def effective_dpi(dpi: int, width_pt: float, height_pt: float, max_pixels: int) -> int:
    scale = dpi / 72.0
    pixels = (width_pt * scale) * (height_pt * scale)
    if pixels <= max_pixels:
        return dpi
    shrink = (max_pixels / pixels) ** 0.5
    reduced = int(dpi * shrink)
    reduced = max(MIN_DPI, reduced)
    if reduced < dpi:
        logger.info("页面像素超限，DPI 由 %d 降为 %d（上限 %d 像素）", dpi, reduced, max_pixels)
    return reduced


def render_page(document: Any, page_index: int, dpi: int, max_pixels: int) -> Any:
    page = document[page_index]
    try:
        width_pt, height_pt = page.get_size()
        render_dpi = effective_dpi(dpi, width_pt, height_pt, max_pixels)
        bitmap = page.render(scale=render_dpi / 72.0)
        try:
            return bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
    finally:
        page.close()


_engine: Any | None = None


def get_engine() -> Any:
    global _engine
    if _engine is None:
        from rapidocr import RapidOCR

        logger.info("初始化 RapidOCR 引擎（首次加载模型可能耗时数秒）")
        _engine = RapidOCR()
    return _engine


def recognize_image(image: Any, min_confidence: float) -> list[OcrLine]:
    output = get_engine()(image)
    texts = output.txts
    scores = output.scores
    boxes = output.boxes
    if texts is None or scores is None or boxes is None:
        return []
    lines: list[OcrLine] = []
    for text, score, box in zip(texts, scores, boxes, strict=False):
        confidence = float(score)
        if confidence < min_confidence:
            continue
        cleaned = text.strip()
        if not cleaned:
            continue
        points = np.asarray(box, dtype=float)
        left = float(points[:, 0].min())
        right = float(points[:, 0].max())
        top = float(points[:, 1].min())
        bottom = float(points[:, 1].max())
        lines.append(OcrLine(-1, cleaned, (left, top, right, bottom), confidence, SOURCE_OCR))
    return lines


def box_to_pdf(
    box_px: tuple[float, float, float, float],
    scale: float,
    page_height_pt: float,
    rotation: int,
    page_width_pt: float,
) -> tuple[float, float, float, float]:
    left_px, top_px, right_px, bottom_px = box_px
    x0 = left_px / scale
    x1 = right_px / scale
    y0 = page_height_pt - bottom_px / scale
    y1 = page_height_pt - top_px / scale
    if rotation == 0:
        return x0, y0, x1, y1
    if rotation == 90:
        return y0, x0, y1, x1
    if rotation == 180:
        return page_width_pt - x1, y0, page_width_pt - x0, y1
    return y0, page_width_pt - x1, y1, page_width_pt - x0


def plan_runs(
    lines: list[OcrLine],
    scale: float,
    page_height_pt: float,
    rotation: int,
    page_width_pt: float,
) -> list[InvisibleRun]:
    runs: list[InvisibleRun] = []
    for line in lines:
        left, bottom, right, top = box_to_pdf(
            line.box_px, scale, page_height_pt, rotation, page_width_pt
        )
        height = top - bottom
        size = max(4.0, height * 0.9) if height > 0 else 10.0
        runs.append(InvisibleRun(line.text, left, bottom, size, max(right - left, 0.0)))
    return runs


def resolve_font() -> Path:
    candidates = [
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simsun.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise OcrError("no CJK font available for writing the OCR text layer")


def default_target(source: Path) -> Path:
    directory = source.parent / OCR_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    return unique_target(directory, f"{source.stem}{OUTPUT_SUFFIX}{source.suffix}")


def _load_reader(source: Path, password: str) -> PdfReader:
    try:
        reader = PdfReader(str(source))
    except (PyPdfError, OSError) as exc:
        raise OcrError(f"failed to read PDF: {exc}") from exc
    if reader.is_encrypted:
        if not password:
            raise EncryptedPdfError(f"PDF is encrypted, password required: {source}")
        try:
            if reader.decrypt(password) == 0:
                raise EncryptedPdfError(f"PDF password is incorrect: {source}")
        except PyPdfError as exc:
            raise EncryptedPdfError(f"failed to decrypt PDF: {exc}") from exc
    if len(reader.pages) == 0:
        raise OcrError("PDF has no pages")
    return reader


def ocr_pdf(
    source: Path,
    *,
    dest: Path | None = None,
    dpi: int = DEFAULT_DPI,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    max_pixels: int = DEFAULT_MAX_PIXELS,
    progress: Callable[[int, int], None] | None = None,
    password: str = "",
) -> Path:
    source = source.expanduser().resolve()
    if not source.is_file():
        raise OcrError(f"file not found: {source}")
    if source.suffix.lower() != ".pdf":
        raise OcrError(f"not a PDF file: {source}")

    reader = _load_reader(source, password)
    total = len(reader.pages)
    writer = PdfWriter()
    writer.append(reader)
    font_path = resolve_font()

    document: Any | None = None
    try:
        document = pdfium.PdfDocument(str(source), password=password or None)
        for index in range(total):
            page = writer.pages[index]
            rotation = page_rotation(page)
            width_pt = float(page.mediabox.width)
            height_pt = float(page.mediabox.height)

            text_layer = extract_text_layer(reader.pages[index])
            if has_usable_text(text_layer):
                logger.info("第 %d 页已有可用文本层，跳过 OCR", index + 1)
            else:
                cdpi = effective_dpi(dpi, width_pt, height_pt, max_pixels)
                image = render_page(document, index, cdpi, max_pixels)
                try:
                    lines = recognize_image(image, min_confidence)
                finally:
                    image.close()
                scale = cdpi / 72.0
                runs = plan_runs(lines, scale, height_pt, rotation, width_pt)
                if runs:
                    append_invisible_text_layer(writer, page, runs, font_path)
                logger.info("第 %d 页完成 OCR，识别 %d 行", index + 1, len(lines))
            if progress is not None:
                progress(index + 1, total)
    finally:
        if document is not None:
            document.close()

    target = dest.expanduser().resolve() if dest is not None else default_target(source)
    atomic_write(target, writer.write)
    return target
