from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

logger = logging.getLogger(__name__)

IPC_JSON = "handleIpc"


class WebBridge(QObject):
    """QWebChannel bridge between the PDF.js front end and the orchestrator.

    The current front end publishes messages through ``ipc.postMessage(JSON)``
    with a ``{type: ...}`` envelope, so ``handleIpc`` is the primary entry and
    stays byte-compatible with the previous tkwry contract. Typed slots are
    exposed as well for a gradual migration to QWebChannel signals.
    """

    ipcReceived = Signal(str)

    def __init__(
        self,
        dispatcher: Callable[[str], None],
        parent: QObject | None = None,
        overlay_dispatcher: Callable[[], Callable[[str], None] | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._dispatcher = dispatcher
        self._overlay_dispatcher = overlay_dispatcher
        self.ipcReceived.connect(self._on_ipc_signal)

    @Slot(str)
    def handleIpc(self, message: str) -> None:  # noqa: N802 - exposed to JS by name
        self._dispatch(message)

    @Slot(str)
    def handleOverlayIpc(self, message: str) -> None:  # noqa: N802 - exposed to JS by name
        if self._overlay_dispatcher is None:
            return
        target = self._overlay_dispatcher()
        if target is None:
            return
        try:
            target(message)
        except Exception:  # noqa: BLE001 - 桥入口禁止向上抛异常
            logger.exception("水印浮层 IPC 分发异常")

    @Slot(int)
    def notifyDocLoaded(self, page_count: int) -> None:  # noqa: N802 - exposed to JS by name
        self._dispatch(_encode({"type": "doc-loaded", "pageCount": page_count}))

    @Slot(int)
    def notifyPageChanged(self, page: int) -> None:  # noqa: N802 - exposed to JS by name
        self._dispatch(_encode({"type": "page-changed", "page": page}))

    @Slot()
    def requestPassword(self) -> None:  # noqa: N802 - exposed to JS by name
        self._dispatch(_encode({"type": "password-request"}))

    @Slot(str, str)
    def saveResult(self, request_id: str, base64_data: str) -> None:  # noqa: N802
        self._dispatch(
            _encode({"type": "save-result", "requestId": request_id, "base64": base64_data})
        )

    @Slot(str, str)
    def saveFailed(self, request_id: str, reason: str) -> None:  # noqa: N802
        self._dispatch(_encode({"type": "save-failed", "requestId": request_id, "reason": reason}))

    def _on_ipc_signal(self, message: str) -> None:
        self._dispatch(message)

    def _dispatch(self, message: str) -> None:
        try:
            self._dispatcher(message)
        except Exception:  # noqa: BLE001 - 桥入口禁止向上抛异常，否则打断 JS 调用返回
            logger.exception("IPC 分发异常")
            return


def _encode(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)
