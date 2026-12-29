from __future__ import annotations

from collections.abc import Callable

from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QMenuBar, QWidget

from layout.lang import available_languages, current_language, tr

HistoryProvider = Callable[[], list[tuple[str, str]]]


class MenuBar(QMenuBar):
    def __init__(
        self,
        parent: QWidget | None,
        actions: dict[str, object],
        history_provider: HistoryProvider | None = None,
    ) -> None:
        super().__init__(parent)
        self._actions = actions
        self._history_provider = history_provider
        self._language_group: QActionGroup | None = None
        self._build_all()

    def _build_all(self) -> None:
        self.clear()
        self._language_group = None
        self._build_file()
        self._build_settings()
        self._build_tools()
        self._build_help()

    def apply_language(self) -> None:
        self._build_all()

    def refresh_recent_files(self) -> None:
        self._build_all()

    def _make_action(self, menu: QMenu, label: str, key: str, accelerator: str = "") -> None:
        callback = self._actions.get(key)
        action = QAction(label, self)
        if accelerator:
            action.setShortcut(accelerator)
        if callable(callback):
            action.triggered.connect(callback)
        else:
            action.setEnabled(False)
        menu.addAction(action)

    def _build_file(self) -> None:
        file_menu = self.addMenu(tr("menu.file"))
        self._make_action(file_menu, tr("menu.file.open"), "open", "Ctrl+O")
        self._make_action(file_menu, tr("menu.file.save"), "save", "Ctrl+S")
        self._make_action(file_menu, tr("menu.file.save_as"), "save_as", "Ctrl+Shift+S")
        self._make_action(file_menu, tr("menu.file.print"), "print", "Ctrl+P")
        self._make_action(file_menu, tr("menu.file.reload"), "reload", "Ctrl+R")
        file_menu.addSeparator()
        self._make_action(file_menu, tr("menu.file.clear_history"), "clear_history")
        file_menu.addMenu(self._build_recent_menu(file_menu))
        file_menu.addSeparator()
        self._make_action(file_menu, tr("menu.file.exit"), "exit", "Ctrl+Q")

    def _build_recent_menu(self, parent: QMenu) -> QMenu:
        recent_menu = QMenu(tr("menu.file.recent_files"), parent)
        items = self._history_provider() if callable(self._history_provider) else []
        if not items:
            empty = QAction(tr("menu.file.recent_empty"), recent_menu)
            empty.setEnabled(False)
            recent_menu.addAction(empty)
        else:
            for label, path in items:
                action = QAction(label, recent_menu)
                action.triggered.connect(self._make_recent_handler(path))
                recent_menu.addAction(action)
        return recent_menu

    def _make_recent_handler(self, path: str) -> Callable[[], None]:
        def handler() -> None:
            self._open_recent(path)

        return handler

    def _build_settings(self) -> None:
        settings_menu = self.addMenu(tr("menu.settings"))
        self._make_action(settings_menu, tr("menu.settings.options"), "options")
        settings_menu.addMenu(self._build_language_menu(settings_menu))

    def _build_language_menu(self, parent: QMenu) -> QMenu:
        language_menu = QMenu(tr("menu.settings.language"), parent)
        group = QActionGroup(language_menu)
        group.setExclusive(True)
        callback = self._actions.get("change_language")
        current = current_language()
        for code, name in available_languages():
            action = QAction(name, language_menu)
            action.setCheckable(True)
            action.setChecked(code == current)
            if callable(callback):
                action.triggered.connect(self._make_language_handler(callback, code))
            else:
                action.setEnabled(False)
            group.addAction(action)
            language_menu.addAction(action)
        self._language_group = group
        return language_menu

    def _make_language_handler(
        self, callback: Callable[[str], object], code: str
    ) -> Callable[[], None]:
        def handler() -> None:
            callback(code)

        return handler

    def _build_tools(self) -> None:
        tools_menu = self.addMenu(tr("menu.tools"))
        self._make_action(tools_menu, tr("menu.tools.merge"), "merge")
        self._make_action(tools_menu, tr("menu.tools.split"), "split")
        self._make_action(tools_menu, tr("menu.tools.delete"), "delete")
        self._make_action(tools_menu, tr("menu.tools.watermark"), "watermark")
        self._make_action(tools_menu, tr("menu.tools.ocr"), "ocr")
        tools_menu.addSeparator()
        self._make_action(tools_menu, tr("menu.tools.encrypt"), "encrypt")
        self._make_action(tools_menu, tr("menu.tools.remove_password"), "remove_password")

    def _build_help(self) -> None:
        help_menu = self.addMenu(tr("menu.help"))
        self._make_action(help_menu, tr("menu.help.welcome"), "welcome")
        self._make_action(help_menu, tr("menu.help.about"), "about")

    def _open_recent(self, path: str) -> None:
        callback = self._actions.get("open_history")
        if callable(callback):
            callback(path)


def build_menubar(
    parent: QWidget | None,
    options: dict[str, object],
    history_provider: HistoryProvider | None = None,
) -> MenuBar:
    return MenuBar(parent, options, history_provider)


__all__ = ["MenuBar", "build_menubar"]
