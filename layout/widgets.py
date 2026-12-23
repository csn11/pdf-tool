from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from layout.lang import tr

if TYPE_CHECKING:
    from tkinter import Event


class Tooltip:
    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 600) -> None:
        self._widget = widget
        self._text = text
        self._delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _schedule(self, _event: Event | None = None) -> None:
        self._cancel()
        self._after_id = self._widget.after(self._delay_ms, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            self._widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self) -> None:
        if self._tip is not None:
            return
        x = self._widget.winfo_rootx() + 12
        y = self._widget.winfo_rooty() + self._widget.winfo_height() + 6
        self._tip = tk.Toplevel(self._widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            self._tip,
            text=self._text,
            background="#ffffe1",
            relief="solid",
            borderwidth=1,
            padx=6,
            pady=2,
        )
        label.pack()

    def _hide(self, _event: Event | None = None) -> None:
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class PasswordDialog(tk.Toplevel):
    def __init__(self, master: tk.Tk, filename: str) -> None:
        super().__init__(master)
        self.title(tr("dialog.password.title"))
        self.resizable(False, False)
        self.transient(master)
        self.result: str | None = None

        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=tr("dialog.password.encrypted", filename=filename)).pack(anchor="w")
        ttk.Label(body, text=tr("dialog.password.prompt")).pack(anchor="w", pady=(8, 2))

        self._var = tk.StringVar()
        self._entry = ttk.Entry(body, textvariable=self._var, show="*", width=32)
        self._entry.pack(fill="x")
        self._entry.focus_set()

        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text=tr("dialog.password.cancel"), command=self._on_cancel).pack(
            side="right"
        )
        ttk.Button(buttons, text=tr("dialog.password.confirm"), command=self._on_ok).pack(
            side="right", padx=(0, 8)
        )

        self.bind("<Return>", lambda _e: self._on_ok())
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.grab_set()
        self.wait_window(self)

    def _on_ok(self) -> None:
        self.result = self._var.get()
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()
