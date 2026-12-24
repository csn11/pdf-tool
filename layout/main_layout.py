from __future__ import annotations

import json
from collections.abc import Callable

from PySide6.QtWidgets import QVBoxLayout, QWidget

from layout.constants import INDEX_PAGE, PDF_VIEWER_PAGE
from layout.lang import messages_for, pdfjs_locale, tr
from layout.menu_bar import HistoryProvider, MenuBar, build_menubar
from layout.qt_web_view import QtWebView
from layout.status_bar import StatusBar
from layout.tab_bar import TabBar


class MainLayout(QWidget):
    def __init__(
        self,
        dispatcher: Callable[[str], None],
        options: dict[str, object] | None = None,
        history_provider: HistoryProvider | None = None,
    ) -> None:
        super().__init__()
        self._options = {} if options is None else options
        self._history_provider = history_provider
        self._dispatcher = dispatcher
        self._pdf_documents: dict[QtWebView, str] = {}

        self.menubar: MenuBar = build_menubar(self, self._options, self._history_provider)

        container = QVBoxLayout(self)
        container.setContentsMargins(0, 0, 0, 0)
        container.setSpacing(0)

        self.tab_bar = TabBar(dispatcher, self)
        container.addWidget(self.tab_bar, 1)

        self.status_bar = StatusBar(self)
        container.addWidget(self.status_bar)

    def set_tab_close_handler(self, handler: Callable[[QtWebView | None], None] | None) -> None:
        self.tab_bar.set_tab_close_handler(handler)

    def set_drop_handler(self, handler: Callable[[list[str]], None] | None) -> None:
        self.tab_bar.set_drop_handler(handler)

    def start(self) -> None:
        self._open_home_tab()
        self.status_bar.set_message(tr("status.frame_ready"))
        self._push_frontend_i18n()

    def _open_home_tab(self) -> QtWebView:
        return self.tab_bar.add_html_tab(
            tr("tab.home"),
            INDEX_PAGE.name,
            mark_home=True,
        )

    def show_home(self) -> bool:
        view = self.tab_bar.home_view()
        if view is not None:
            self.tab_bar.select_view(view)
            return False
        self._open_home_tab()
        self._push_frontend_i18n()
        return True

    def apply_language(self) -> None:
        self.menubar.apply_language()
        self._push_frontend_i18n()
        self._reload_pdf_tabs()

    def _reload_pdf_tabs(self) -> None:
        locale = pdfjs_locale()
        for view, relative_url in list(self._pdf_documents.items()):
            self._apply_pdf_locale(view, relative_url, locale)

    def reload_current(self) -> bool:
        view = self.tab_bar.current_view()
        if view is None:
            return False
        relative_url = self._pdf_documents.get(view)
        if relative_url is not None:
            self._apply_pdf_locale(view, relative_url, pdfjs_locale())
            return False
        view.reload()
        if view is self.tab_bar.home_view():
            self._push_frontend_i18n()
            return True
        return False

    def reload_pdf_view(self, view: QtWebView) -> None:
        relative_url = self._pdf_documents.get(view)
        if relative_url is None:
            return
        self._apply_pdf_locale(view, relative_url, pdfjs_locale())

    def refresh_recent_files(self) -> None:
        self.menubar.refresh_recent_files()

    def _push_frontend_i18n(self) -> None:
        messages = {key: value for key, value in messages_for().items() if key.startswith("home.")}
        payload = json.dumps(messages, ensure_ascii=False)
        script = f"window.applyI18n && window.applyI18n({payload});"
        view = self.tab_bar.home_view()
        if view is not None:
            view.when_loaded(self._run_script(view, script))

    def push_history(self, items: list[dict[str, str]]) -> None:
        view = self.tab_bar.home_view()
        if view is None:
            return
        payload = json.dumps(items, ensure_ascii=False)
        script = f"window.renderHistory && window.renderHistory({payload});"
        view.when_loaded(self._run_script(view, script))

    def open_pdf_tab(self, title: str, relative_url: str) -> QtWebView:
        view = self.tab_bar.add_pdf_tab(
            title,
            PDF_VIEWER_PAGE,
            query=f"locale={pdfjs_locale()}",
        )
        self._pdf_documents[view] = relative_url
        payload = json.dumps(relative_url, ensure_ascii=False)
        script = f"window.DesktopPdf && window.DesktopPdf.openPdf({payload});"
        view.when_loaded(self._run_script(view, script))
        return view

    def open_html_tab(
        self,
        title: str,
        page: str,
        dispatcher: Callable[[str], None] | None = None,
        drop_handler: Callable[[list[str]], None] | None = None,
    ) -> QtWebView:
        return self.tab_bar.add_html_tab(
            title, page, dispatcher=dispatcher, drop_handler=drop_handler
        )

    def _apply_pdf_locale(self, view: QtWebView, relative_url: str, locale: str) -> None:
        view.set_query(f"locale={locale}")
        view.reload()
        payload = json.dumps(relative_url, ensure_ascii=False)
        script = f"window.DesktopPdf && window.DesktopPdf.openPdf({payload});"
        view.when_loaded(self._run_script(view, script))

    def current_pdf_view(self) -> QtWebView | None:
        view = self.tab_bar.current_view()
        if view is None or view not in self._pdf_documents:
            return None
        return view

    def save_pdf(self, view: QtWebView, request_id: str) -> None:
        payload = json.dumps(request_id, ensure_ascii=False)
        script = f"window.DesktopPdf && window.DesktopPdf.save({payload});"
        view.when_loaded(self._run_script(view, script))

    def save_as_pdf(self, view: QtWebView, request_id: str) -> None:
        payload = json.dumps(request_id, ensure_ascii=False)
        script = f"window.DesktopPdf && window.DesktopPdf.saveAs({payload});"
        view.when_loaded(self._run_script(view, script))

    def _run_script(self, view: QtWebView, script: str) -> Callable[[], None]:
        def action() -> None:
            view.eval_js(script)

        return action
