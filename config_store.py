from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from file_manager import atomic_write_text

logger = logging.getLogger(__name__)

SETTINGS_FILE_NAME = "settings.json"


class ConfigStore:
    def __init__(self, config_dir: Path) -> None:
        self._dir = config_dir
        self._file = config_dir / SETTINGS_FILE_NAME
        self._data: dict[str, Any] = self._load()

    @property
    def file_path(self) -> Path:
        return self._file

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._save()

    def _load(self) -> dict[str, Any]:
        if not self._file.is_file():
            return {}
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("配置文件读取失败，使用默认配置：%s", self._file)
            return {}
        if not isinstance(raw, dict):
            logger.warning("配置文件格式非法，使用默认配置：%s", self._file)
            return {}
        return raw

    def _save(self) -> None:
        text = json.dumps(self._data, ensure_ascii=False, indent=2)
        atomic_write_text(self._file, text)


__all__ = ["ConfigStore", "SETTINGS_FILE_NAME"]
