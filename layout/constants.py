from __future__ import annotations

from pathlib import Path

APP_NAME = "PDF Tool"
APP_VERSION = "0.1.0"
APP_LICENSE = "Apache-2.0"
APP_COPYRIGHT = "Copyright 2026 PDF Tool"

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
STATIC_DIR: Path = PROJECT_ROOT / "static"
INDEX_PAGE: Path = STATIC_DIR / "index.html"
PDF_VIEWER_PAGE = "pdf_viewer.html"
MERGE_PAGE = "merge.html"
SPLIT_PAGE = "split.html"
DELETE_PAGE = "delete.html"
WATERMARK_PAGE = "watermark.html"
WATERMARK_OVERLAY_PAGE = "watermark_overlay.html"
OCR_PAGE = "ocr.html"
ASSETS_DIR: Path = PROJECT_ROOT / "assets"
ICON_PATH: Path = ASSETS_DIR / "app.ico"
CONFIG_DIR: Path = PROJECT_ROOT / "config"
LOG_DIR: Path = PROJECT_ROOT / "logs"

UI_FONT = "Microsoft YaHei UI"
UI_FONT_SIZE = 10

POLL_INTERVAL_MS = 30
JS_BATCH_LIMIT = 50
