from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from layout.lang import tr


class PasswordDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        filename: str,
        incorrect: bool = False,
        prompt_key: str | None = None,
        confirm: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("dialog.password.title"))
        self.setModal(True)
        self.setMinimumWidth(360)
        self._confirm_input: QLineEdit | None = None
        self._error_label: QLabel | None = None

        self._layout = QVBoxLayout(self)
        layout = self._layout
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(QLabel(tr("dialog.password.encrypted", filename=filename)))
        if incorrect:
            prompt = tr("dialog.password.incorrect")
        elif prompt_key is not None:
            prompt = tr(prompt_key)
        else:
            prompt = tr("dialog.password.prompt")
        layout.addWidget(QLabel(prompt))

        self._input = QLineEdit(self)
        self._input.setEchoMode(QLineEdit.EchoMode.Password)
        self._input.setPlaceholderText(tr("dialog.password.prompt"))
        self._input.returnPressed.connect(self._on_accept)
        layout.addWidget(self._input)

        if confirm:
            self._confirm_input = QLineEdit(self)
            self._confirm_input.setEchoMode(QLineEdit.EchoMode.Password)
            self._confirm_input.setPlaceholderText(tr("dialog.password.confirm_input"))
            self._confirm_input.returnPressed.connect(self._on_accept)
            layout.addWidget(self._confirm_input)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("dialog.password.confirm"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("dialog.password.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def password(self) -> str:
        return self._input.text()

    def _show_error(self, message: str) -> None:
        if self._error_label is None:
            self._error_label = QLabel(self)
            self._error_label.setStyleSheet("color: #c0392b;")
            self._layout.addWidget(self._error_label)
        self._error_label.setText(message)
        self._error_label.show()

    def _on_accept(self) -> None:
        text = self._input.text()
        if not text:
            self._show_error(tr("dialog.password.empty"))
            return
        if self._confirm_input is not None:
            if text != self._confirm_input.text():
                self._show_error(tr("dialog.password.mismatch"))
                return
        self.accept()


def ask_password(
    parent: QWidget | None,
    filename: str,
    incorrect: bool = False,
    prompt_key: str | None = None,
    confirm: bool = False,
) -> str | None:
    dialog = PasswordDialog(
        parent,
        filename,
        incorrect=incorrect,
        prompt_key=prompt_key,
        confirm=confirm,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    text = dialog.password()
    return text or None
