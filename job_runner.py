from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

logger = logging.getLogger(__name__)

ProgressFn = Callable[[int, int], None]
WorkFn = Callable[[ProgressFn], Any]
DoneFn = Callable[[Any], None]
ErrorFn = Callable[[Exception], None]

__all__ = ["JobRunner", "ProgressFn", "WorkFn", "DoneFn", "ErrorFn"]


class _WorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(object)
    progress = Signal(int, int)


class _Worker(QRunnable):
    def __init__(self, work: WorkFn) -> None:
        super().__init__()
        self._work = work
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            result = self._work(self._emit_progress)
        except Exception as exc:  # noqa: BLE001 - 后台异常须回主线程，禁止静默吞掉
            logger.exception("后台任务异常")
            self.signals.failed.emit(exc)
            return
        self.signals.finished.emit(result)

    def _emit_progress(self, current: int, total: int) -> None:
        self.signals.progress.emit(current, total)


class JobRunner(QObject):
    """Single background task runner shared by the orchestrator.

    Only one task may run at a time. ``work`` receives a ``progress`` callback
    and must never touch Qt widgets; results are delivered back on the GUI
    thread through the worker signals (Qt auto-uses a queued connection).
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._worker: _Worker | None = None

    def is_busy(self) -> bool:
        return self._worker is not None

    def start(
        self,
        work: WorkFn,
        on_done: DoneFn | None = None,
        on_error: ErrorFn | None = None,
        on_progress: ProgressFn | None = None,
        label: str = "",
    ) -> bool:
        if self._worker is not None:
            return False
        worker = _Worker(work)
        worker.setAutoDelete(False)
        self._worker = worker
        if on_progress is not None:
            worker.signals.progress.connect(on_progress)
        worker.signals.finished.connect(self._make_done(worker, on_done))
        worker.signals.failed.connect(self._make_failed(worker, on_error))
        logger.info("后台任务开始：%s", label)
        self._pool.start(worker)
        return True

    def wait_for_done(self, timeout_ms: int = 30000) -> None:
        self._pool.waitForDone(timeout_ms)

    def _make_done(self, worker: _Worker, on_done: DoneFn | None) -> DoneFn:
        def handler(result: Any) -> None:
            self._clear(worker)
            if on_done is not None:
                on_done(result)

        return handler

    def _make_failed(self, worker: _Worker, on_error: ErrorFn | None) -> ErrorFn:
        def handler(exc: Exception) -> None:
            self._clear(worker)
            if on_error is not None:
                on_error(exc)

        return handler

    def _clear(self, worker: _Worker) -> None:
        if self._worker is worker:
            self._worker = None
