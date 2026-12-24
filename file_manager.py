from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

HISTORY_MAX_ENTRIES = 20
HISTORY_FILE_NAME = "open_history.json"
APP_DATA_DIR_NAME = "PdfTool"
PREVIEW_DIR_NAME = ".preview"
PREVIEW_URL_PREFIX = f"/{PREVIEW_DIR_NAME}/"


@dataclass(frozen=True)
class HistoryEntry:
    name: str
    path: str
    opened_at: str


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA")
    if base:
        return Path(base) / APP_DATA_DIR_NAME
    return Path.home() / f".{APP_DATA_DIR_NAME.lower()}"


def normalize_file_path(raw: str | os.PathLike[str]) -> Path | None:
    try:
        resolved = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        logger.warning("路径规范化失败：%s", raw)
        return None
    if not resolved.is_file():
        return None
    return resolved


def atomic_write_text(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, dest)
    except OSError:
        logger.exception("历史记录写入失败：%s", dest)
        tmp_path.unlink(missing_ok=True)


def atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_path, dest)
    except OSError:
        logger.exception("文件写入失败：%s", dest)
        tmp_path.unlink(missing_ok=True)
        raise


def save_pdf_bytes(dest: Path, data: bytes) -> None:
    atomic_write_bytes(dest, data)


class HistoryStore:
    def __init__(self, data_dir: Path | None = None) -> None:
        self._data_dir = app_data_dir() if data_dir is None else data_dir
        self._file = self._data_dir / HISTORY_FILE_NAME
        self._entries: list[HistoryEntry] = self._load()

    @property
    def file_path(self) -> Path:
        return self._file

    def entries(self) -> list[HistoryEntry]:
        return list(self._entries)

    def record(self, raw_path: str | os.PathLike[str]) -> bool:
        resolved = normalize_file_path(raw_path)
        if resolved is None:
            return False
        entry = HistoryEntry(
            name=resolved.name,
            path=str(resolved),
            opened_at=_now_iso(),
        )
        self._entries = [item for item in self._entries if item.path != entry.path]
        self._entries.insert(0, entry)
        self._entries = self._entries[:HISTORY_MAX_ENTRIES]
        self._save()
        return True

    def remove(self, path: str) -> None:
        self._entries = [item for item in self._entries if item.path != path]
        self._save()

    def clear(self) -> None:
        self._entries = []
        self._save()

    def _load(self) -> list[HistoryEntry]:
        if not self._file.is_file():
            return []
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("历史记录读取失败，忽略并重建：%s", self._file)
            return []
        if not isinstance(raw, list):
            logger.warning("历史记录格式非法，忽略：%s", self._file)
            return []
        entries: list[HistoryEntry] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            path = item.get("path")
            opened_at = item.get("opened_at")
            if not isinstance(name, str) or not isinstance(path, str):
                continue
            if not isinstance(opened_at, str):
                opened_at = ""
            if not Path(path).is_file():
                continue
            entries.append(HistoryEntry(name=name, path=path, opened_at=opened_at))
        return entries[:HISTORY_MAX_ENTRIES]

    def _save(self) -> None:
        payload = [
            {"name": item.name, "path": item.path, "opened_at": item.opened_at}
            for item in self._entries
        ]
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        atomic_write_text(self._file, text)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def is_pdf_file(raw: str | os.PathLike[str]) -> bool:
    return normalize_file_path(raw) is not None and Path(raw).suffix.lower() == ".pdf"


class PreviewStore:
    def __init__(self, site_root: Path) -> None:
        self._dir = site_root / PREVIEW_DIR_NAME

    def reset(self) -> None:
        if not self._dir.is_dir():
            return
        try:
            shutil.rmtree(self._dir)
        except OSError:
            logger.warning("预览目录清理失败：%s", self._dir)

    def new_target(self) -> Path:
        self._dir.mkdir(parents=True, exist_ok=True)
        return self._dir / f"{uuid.uuid4().hex}.pdf"

    def target_for(self, name: str) -> Path:
        self._dir.mkdir(parents=True, exist_ok=True)
        return self._dir / Path(name).name

    def stage(self, source: str | os.PathLike[str]) -> tuple[str, str] | None:
        resolved = normalize_file_path(source)
        if resolved is None or resolved.suffix.lower() != ".pdf":
            return None
        dest = self.new_target()
        try:
            shutil.copyfile(resolved, dest)
        except OSError:
            logger.exception("预览副本创建失败：%s", resolved)
            return None
        return dest.name, PREVIEW_URL_PREFIX + dest.name

    def remove(self, name: str) -> None:
        target = (self._dir / name).resolve()
        if target.parent != self._dir.resolve():
            logger.warning("拒绝删除越界预览文件：%s", name)
            return
        try:
            target.unlink(missing_ok=True)
        except OSError:
            logger.warning("预览副本删除失败：%s", target)

    def relative_url(self, name: str) -> str:
        target = (self._dir / name).resolve()
        if target.parent != self._dir.resolve():
            raise ValueError(f"非法预览路径：{name}")
        return PREVIEW_URL_PREFIX + target.name
