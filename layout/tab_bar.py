from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QTabWidget, QWidget

from layout.qt_web_view import DropHandler, QtWebView


class TabBar(QTabWidget):
    def __init__(
        self,
        dispatcher: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dispatcher = dispatcher
        self._on_close: Callable[[QtWebView | None], None] | None = None
        self._home_view: QtWebView | None = None
        self._drop_handler: DropHandler | None = None
        self.setTabsClosable(True)
        self.setDocumentMode(True)
        self.tabCloseRequested.connect(self._on_tab_close_requested)

    def set_drop_handler(self, handler: DropHandler | None) -> None:
        self._drop_handler = handler
        for index in range(self.count()):
            widget = self.widget(index)
            if isinstance(widget, QtWebView):
                widget.set_drop_handler(handler)

    def set_tab_close_handler(self, handler: Callable[[QtWebView | None], None] | None) -> None:
        self._on_close = handler

    def add_html_tab(
        self,
        title: str,
        page: str,
        query: str = "",
        mark_home: bool = False,
        dispatcher: Callable[[str], None] | None = None,
        drop_handler: DropHandler | None = None,
    ) -> QtWebView:
        view = QtWebView(
            dispatcher or self._dispatcher,
            page,
            query=query,
            parent=self,
            drop_handler=self._drop_handler if drop_handler is None else drop_handler,
        )
        index = self.addTab(view, title)
        self.setCurrentIndex(index)
        if mark_home:
            self._home_view = view
        view.load()
        return view

    def add_pdf_tab(self, title: str, page: str, query: str = "") -> QtWebView:
        return self.add_html_tab(title, page, query=query)

    def home_view(self) -> QtWebView | None:
        return self._home_view

    def select_view(self, view: QtWebView) -> bool:
        index = self.indexOf(view)
        if index < 0:
            return False
        self.setCurrentIndex(index)
        return True

    def current_view(self) -> QtWebView | None:
        widget = self.currentWidget()
        if isinstance(widget, QtWebView):
            return widget
        return None

    def close_current_tab(self) -> None:
        self._close_widget(self.currentWidget())

    def close_view(self, view: QtWebView) -> None:
        self._close_widget(view)

    def close_all(self) -> None:
        while self.count() > 0:
            widget = self.widget(0)
            self._detach(0, widget)
        self._home_view = None

    def tab_count(self) -> int:
        return self.count()

    def _on_tab_close_requested(self, index: int) -> None:
        self._close_widget(self.widget(index))

    def _close_widget(self, widget: QWidget | None) -> None:
        if widget is None:
            return
        index = self.indexOf(widget)
        if index < 0:
            return
        view = widget if isinstance(widget, QtWebView) else None
        self._detach(index, widget)
        if self._on_close is not None:
            self._on_close(view)

    def _detach(self, index: int, widget: QWidget | None) -> None:
        if widget is self._home_view:
            self._home_view = None
        self.removeTab(index)
        if widget is not None:
            widget.deleteLater()
