from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Q_ARG, QMetaObject, Qt, QThread, QUrl, QUrlQuery, Slot
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QVBoxLayout, QWidget

from scheme_handler import SCHEME_HOST
from web_bridge import WebBridge

logger = logging.getLogger(__name__)

DropHandler = Callable[[list[str]], None]


class DropAwareWebEngineView(QWebEngineView):
    """WebView that forwards dropped local file paths instead of navigating.

    Qt WebEngine consumes file drops by default and tries to open the dropped
    file as a URL, which fails for local PDFs. Overriding the drag events lets
    the application open the dropped files as PDF tabs while non-file drags
    (text, images from a browser) still flow to the embedded page.
    """

    def __init__(
        self,
        on_drop: DropHandler | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_drop = on_drop
        self.setAcceptDrops(True)

    def _local_pdf_paths(self, event: QDropEvent | QDragEnterEvent | QDragMoveEvent) -> list[str]:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            if path.lower().endswith(".pdf"):
                paths.append(path)
        return paths

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 - Qt override
        if self._local_pdf_paths(event):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802 - Qt override
        if self._local_pdf_paths(event):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 - Qt override
        paths = self._local_pdf_paths(event)
        if paths and self._on_drop is not None:
            event.acceptProposedAction()
            self._on_drop(paths)
            return
        super().dropEvent(event)


class QtWebView(QWidget):
    def __init__(
        self,
        dispatcher: Callable[[str], None],
        page: str,
        query: str = "",
        parent: QWidget | None = None,
        drop_handler: DropHandler | None = None,
    ) -> None:
        super().__init__(parent)
        self._page = page
        self._base_page = page
        self._query = query
        self._loaded = False
        self._embedded = False
        self._embed_page: str | None = None
        self._embed_query: QUrlQuery | None = None
        self._overlay_dispatch: Callable[[str], None] | None = None
        self._on_loaded: list[Callable[[], None]] = []
        self._pending_scripts: list[str] = []
        self._drop_handler = drop_handler

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._view = DropAwareWebEngineView(self._handle_drop, self)
        layout.addWidget(self._view)

        self.bridge = WebBridge(dispatcher, self, overlay_dispatcher=self._current_overlay)
        self._channel = QWebChannel(self._view.page())
        self._channel.registerObject("bridge", self.bridge)
        self._view.page().setWebChannel(self._channel)

        self._view.loadFinished.connect(self._on_load_finished)

    def set_drop_handler(self, handler: DropHandler | None) -> None:
        self._drop_handler = handler

    def _handle_drop(self, paths: list[str]) -> None:
        if self._drop_handler is not None:
            self._drop_handler(paths)

    def load(self) -> None:
        self._view.load(QUrl(self._page_url(self._page)))

    def show_page(self, page: str) -> None:
        self._page = page
        self._loaded = False
        self._view.load(QUrl(self._page_url(self._page)))

    def set_query(self, query: str) -> None:
        self._query = query

    def reload(self) -> None:
        self.show_page(self._page)

    def eval_js(self, script: str) -> None:
        if QThread.currentThread() is not self.thread():
            QMetaObject.invokeMethod(
                self,
                "_eval_js_on_gui",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(str, script),
            )
            return
        self._eval_js_on_gui(script)

    @Slot(str)
    def _eval_js_on_gui(self, script: str) -> None:
        if self._loaded:
            self._view.page().runJavaScript(script)
        else:
            self._pending_scripts.append(script)

    def when_loaded(self, callback: Callable[[], None]) -> None:
        if self._loaded:
            callback()
        else:
            self._on_loaded.append(callback)

    def is_embedded(self) -> bool:
        return self._embedded

    def set_embedded_load(self, page: str, payload: str) -> None:
        """Stage a page that receives its context through the URL query."""
        query = QUrlQuery()
        query.addQueryItem("data", payload)
        self._embed_page = page
        self._embed_query = query
        if self._loaded:
            self.show_embedded()

    def show_embedded(self) -> None:
        if self._embed_page is None or self._embed_query is None:
            self._back_to_base()
            return
        url = QUrl(self._page_url(self._embed_page))
        url.setQuery(self._embed_query)
        self._embedded = True
        self._loaded = False
        self._view.load(url)

    def show_base(self) -> None:
        self._embedded = False
        self._embed_page = None
        self._embed_query = None
        self._overlay_dispatch = None
        self.show_page(self._base_page)

    def _back_to_base(self) -> None:
        self._embedded = False
        self._view.load(QUrl(self._page_url(self._base_page)))

    def _current_overlay(self) -> Callable[[str], None] | None:
        return self._overlay_dispatch

    def set_overlay_dispatch(self, dispatcher: Callable[[str], None] | None) -> None:
        self._overlay_dispatch = dispatcher

    def forward_overlay_ipc(self, message: str) -> None:
        if self._overlay_dispatch is not None:
            self._overlay_dispatch(message)

    def when_ready(self, callback: Callable[[], None]) -> None:
        self.when_loaded(callback)

    def _page_url(self, page: str) -> str:
        url = f"{SCHEME_HOST}://local/{page}"
        if self._query:
            url = f"{url}?{self._query}"
        return url

    def _on_load_finished(self, ok: bool) -> None:
        if not ok:
            logger.warning("页面加载失败：%s", self._page)
            return
        self._loaded = True
        scripts, self._pending_scripts = self._pending_scripts, []
        for script in scripts:
            self._view.page().runJavaScript(script)
        callbacks, self._on_loaded = self._on_loaded, []
        for callback in callbacks:
            callback()
