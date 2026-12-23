from __future__ import annotations

from PySide6.QtWidgets import QLabel, QStatusBar, QWidget

from layout.lang import tr


class StatusBar(QStatusBar):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = QLabel(tr("status.idle"), self)
        self._label.setContentsMargins(6, 0, 6, 0)
        self.addWidget(self._label, 1)

    def set_message(self, text: str) -> None:
        self._label.setText(text)
