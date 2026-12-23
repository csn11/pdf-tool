from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import sys
from datetime import datetime
from pathlib import Path
from typing import TextIO

LOG_FILE_PREFIX = "app"
STREAM_FILE_PREFIX = "stream"
FAULT_FILE_PREFIX = "fault"
LOG_FILE_SUFFIX = ".log"
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 3

_configured = False
_fault_stream: TextIO | None = None
_stream_file: TextIO | None = None
_original_stdout: TextIO | None = None
_original_stderr: TextIO | None = None


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def log_file_path(log_dir: Path) -> Path:
    return log_dir / f"{LOG_FILE_PREFIX}_{_stamp()}{LOG_FILE_SUFFIX}"


def _redirect_streams(log_dir: Path) -> None:
    global _stream_file, _original_stdout, _original_stderr
    stream_path = log_dir / f"{STREAM_FILE_PREFIX}_{_stamp()}{LOG_FILE_SUFFIX}"
    stream = open(stream_path, "a", encoding="utf-8", buffering=1)
    _stream_file = stream
    _original_stdout = sys.stdout
    _original_stderr = sys.stderr
    sys.stdout = stream
    sys.stderr = stream


def _restore_streams() -> None:
    global _stream_file, _original_stdout, _original_stderr
    if _original_stdout is not None:
        sys.stdout = _original_stdout
        _original_stdout = None
    if _original_stderr is not None:
        sys.stderr = _original_stderr
        _original_stderr = None
    if _stream_file is not None:
        try:
            _stream_file.flush()
            _stream_file.close()
        except Exception:  # noqa: BLE001 - 关闭阶段仅忽略
            pass
        _stream_file = None


def _enable_faulthandler(log_dir: Path) -> None:
    global _fault_stream
    fault_path = log_dir / f"{FAULT_FILE_PREFIX}_{_stamp()}{LOG_FILE_SUFFIX}"
    stream = open(fault_path, "a", encoding="utf-8", buffering=1)
    faulthandler.enable(file=stream, all_threads=True)
    _fault_stream = stream


def setup_logging(log_dir: Path, level: int = logging.INFO) -> Path:
    global _configured
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_file_path(log_dir)
    if _configured:
        return path

    _redirect_streams(log_dir)

    root = logging.getLogger()
    root.setLevel(level)

    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

    file_handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(level)
    root.addHandler(file_handler)

    _enable_faulthandler(log_dir)

    _configured = True
    root.info("日志已初始化，输出文件：%s", path)
    root.info("崩溃栈（faulthandler）输出目录：%s", log_dir)
    return path


def shutdown_logging() -> None:
    global _fault_stream, _configured
    try:
        faulthandler.disable()
    except Exception:  # noqa: BLE001 - 关闭阶段仅忽略
        pass
    if _fault_stream is not None:
        try:
            _fault_stream.flush()
            _fault_stream.close()
        except Exception:  # noqa: BLE001 - 关闭阶段仅忽略
            pass
        _fault_stream = None

    handlers = logging.getLogger().handlers[:]
    for handler in handlers:
        try:
            handler.flush()
            handler.close()
        except Exception:  # noqa: BLE001 - 关闭阶段仅忽略
            pass
        logging.getLogger().removeHandler(handler)

    _restore_streams()
    _configured = False
