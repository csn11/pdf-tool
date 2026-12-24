from __future__ import annotations

import base64
import binascii
import ctypes
import json
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtGui import QIcon
from PySide6.QtWebEngineCore import QWebEngineProfile, qWebEngineChromiumVersion
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox

from config_store import ConfigStore
from file_manager import (
    PREVIEW_DIR_NAME,
    HistoryStore,
    PreviewStore,
    is_pdf_file,
    normalize_file_path,
    save_pdf_bytes,
)
from job_runner import JobRunner, ProgressFn
from layout.constants import (
    APP_COPYRIGHT,
    APP_LICENSE,
    APP_NAME,
    APP_VERSION,
    CONFIG_DIR,
    DELETE_PAGE,
    ICON_PATH,
    LOG_DIR,
    MERGE_PAGE,
    SPLIT_PAGE,
    STATIC_DIR,
)
from layout.dialogs import ask_password
from layout.lang import messages_for, set_language, tr
from layout.main_layout import MainLayout
from layout.qt_web_view import QtWebView
from log_setup import setup_logging, shutdown_logging
from pdf_print import print_pdf, resolve_print_source
from scheme_handler import SCHEME_NAME, StaticSchemeHandler, register_scheme
from tools.crypto_service import (
    CryptoError,
    PasswordIncorrectError,
    decrypt_to_file,
    encrypt_in_place,
    probe_encryption,
    reencrypt_bytes,
    remove_password_in_place,
    verify_password,
)
from tools.delete_service import delete_pages
from tools.merge_service import MergeError, merge_pdfs
from tools.split_service import (
    SplitError,
    build_jobs,
    output_dir_for,
    parse_size,
    probe_page_count,
    split_pdf,
    split_pdf_by_size,
)

logger = logging.getLogger(__name__)

JobWork = Callable[[], Any]
JobDone = Callable[[Any], None]


class MainWindow(QMainWindow):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self._app = app
        self._history = HistoryStore()
        self._preview = PreviewStore(STATIC_DIR)
        self._config = ConfigStore(CONFIG_DIR)
        self._jobs = JobRunner(self)
        self._tab_previews: dict[int, str] = {}
        self._tab_sources: dict[int, str] = {}
        self._pending_saves: dict[str, int] = {}
        self._pending_save_cipher: dict[str, str | None] = {}
        self._pending_save_as: dict[str, int] = {}
        self._sender_view: QtWebView | None = None
        self._last_pick_dir: str = str(self._config.get("last_pick_dir", "") or "")
        self._preview.reset()
        self._apply_saved_language()

        self.main_layout = MainLayout(
            self.handle_ipc, self._toolbar_options(), self._recent_files_provider
        )
        self.setCentralWidget(self.main_layout)
        self.setMenuBar(self.main_layout.menubar)
        self.main_layout.set_tab_close_handler(self._on_tab_closed)
        self.main_layout.set_drop_handler(self._on_files_dropped)

        handler = StaticSchemeHandler(STATIC_DIR, self)
        QWebEngineProfile.defaultProfile().installUrlSchemeHandler(SCHEME_NAME, handler)
        self._scheme_handler = handler

    def _apply_saved_language(self) -> None:
        saved = self._config.get("language")
        if isinstance(saved, str):
            set_language(saved)

    def _toolbar_options(self) -> dict[str, object]:
        return {
            "open": self.open_file,
            "save": self.save_current_pdf,
            "save_as": self.save_as_current_pdf,
            "print": self.print_current_pdf,
            "reload": self.reload_current,
            "clear_history": self.clear_history,
            "open_history": self.open_history_path,
            "exit": self.close,
            "options": lambda: self._not_implemented(tr("menu.settings.options")),
            "change_language": self.change_language,
            "merge": self.open_merge_tab,
            "split": self.open_split_tab,
            "delete": self.open_delete_tab,
            "remove_password": self.remove_password_current,
            "encrypt": self.encrypt_current,
            "welcome": self.show_home,
            "about": self.show_about,
        }

    def _recent_files_provider(self) -> list[tuple[str, str]]:
        return [(entry.name, entry.path) for entry in self._history.entries()]

    def change_language(self, code: str) -> None:
        if set_language(code):
            self._config.set("language", code)
            self.main_layout.apply_language()
            logger.info("界面语言已切换为：%s", code)

    def show_home(self) -> None:
        if self.main_layout.show_home():
            self._refresh_history()
            logger.info("已打开主页标签")

    def reload_current(self) -> None:
        if self.main_layout.reload_current():
            self._refresh_history()
            logger.info("已重载当前标签页")

    def save_current_pdf(self) -> None:
        view = self.main_layout.current_pdf_view()
        if view is None:
            self.main_layout.status_bar.set_message(tr("status.save_no_pdf"))
            logger.debug("保存被忽略：当前标签不是 PDF")
            return
        source = self._tab_sources.get(id(view))
        if not source:
            self.main_layout.status_bar.set_message(tr("status.save_no_pdf"))
            logger.debug("保存被忽略：未记录源文件路径")
            return
        answer = QMessageBox.question(
            self,
            tr("dialog.save.title"),
            tr("dialog.save.confirm", path=source),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            logger.info("用户取消覆盖保存：%s", source)
            return
        self._begin_save(view, Path(source))

    def _begin_save(self, view: QtWebView, source: Path) -> None:
        try:
            encrypted = probe_encryption(source)
        except CryptoError as exc:
            logger.warning("保存前加密检测失败：%s", exc)
            QMessageBox.critical(self, tr("dialog.error_title"), str(exc))
            return
        password: str | None = None
        if encrypted:
            password = self._prompt_save_password(source)
            if password is None:
                self.main_layout.status_bar.set_message(tr("status.save_cancelled"))
                logger.info("用户取消加密保存：%s", source)
                return
        request_id = f"save-{id(view)}-{len(self._pending_saves)}"
        self._pending_saves[request_id] = id(view)
        self._pending_save_cipher[request_id] = password
        self.main_layout.status_bar.set_message(tr("status.saving"))
        self.main_layout.save_pdf(view, request_id)
        logger.info("已请求保存 PDF：%s（加密=%s）", source, password is not None)

    def _prompt_save_password(self, source: Path) -> str | None:
        incorrect = False
        while True:
            password = ask_password(
                self,
                source.name,
                incorrect=incorrect,
                prompt_key="dialog.password.save_encrypted",
            )
            if password is None:
                return None
            try:
                if verify_password(source, password):
                    return password
            except CryptoError as exc:
                logger.warning("保存密码校验失败：%s", exc)
                QMessageBox.critical(self, tr("dialog.error_title"), str(exc))
                return None
            incorrect = True
            logger.warning("保存密码错误：%s", source)

    def _save_result_action(self, request_id: str, encoded: str) -> Callable[[], None]:
        def action() -> None:
            self._write_saved_pdf(request_id, encoded)

        return action

    def _save_failed_action(self, request_id: str, reason: str) -> Callable[[], None]:
        def action() -> None:
            self._pending_saves.pop(request_id, None)
            self._pending_save_cipher.pop(request_id, None)
            self.main_layout.status_bar.set_message(tr("status.save_failed", reason=reason))
            logger.warning("PDF 保存失败（%s）：%s", request_id, reason)

        return action

    def _write_saved_pdf(self, request_id: str, encoded: str) -> None:
        view_key = self._pending_saves.pop(request_id, None)
        if view_key is None:
            return
        source = self._tab_sources.get(view_key)
        if not source:
            self.main_layout.status_bar.set_message(tr("status.save_no_pdf"))
            return
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            self.main_layout.status_bar.set_message(tr("status.save_failed", reason="bad-payload"))
            return
        password = self._pending_save_cipher.pop(request_id, None)
        try:
            if password is not None:
                data = reencrypt_bytes(data, password)
            save_pdf_bytes(Path(source), data)
        except CryptoError as exc:
            logger.warning("PDF 重新加密失败：%s", source)
            self.main_layout.status_bar.set_message(tr("status.save_failed", reason=exc))
            QMessageBox.critical(
                self,
                tr("dialog.error_title"),
                tr("dialog.save.failed_message", path=source, error=exc),
            )
            return
        except OSError as exc:
            logger.exception("PDF 保存失败：%s", source)
            self.main_layout.status_bar.set_message(tr("status.save_failed", reason=exc))
            QMessageBox.critical(
                self,
                tr("dialog.error_title"),
                tr("dialog.save.failed_message", path=source, error=exc),
            )
            return
        self.main_layout.status_bar.set_message(tr("status.saved", path=source))
        logger.info("PDF 已保存到源文件：%s（加密=%s）", source, password is not None)

    def start(self) -> None:
        self.resize(1100, 720)
        self.setMinimumSize(800, 520)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setWindowTitle(tr("window.title"))
        self.main_layout.start()
        self._refresh_history()

    def _refresh_history(self) -> None:
        items = [{"name": entry.name, "path": entry.path} for entry in self._history.entries()]
        self.main_layout.push_history(items)
        self.main_layout.refresh_recent_files()

    def clear_history(self) -> None:
        self._history.clear()
        self._refresh_history()
        self.main_layout.status_bar.set_message(tr("status.history_cleared"))

    def _not_implemented(self, action: str) -> None:
        self.main_layout.status_bar.set_message(tr("status.unimplemented", action=action))

    def show_about(self) -> None:
        text = tr(
            "dialog.about.text",
            name=APP_NAME,
            version=APP_VERSION,
            license=APP_LICENSE,
            copyright=APP_COPYRIGHT,
            chromium=qWebEngineChromiumVersion(),
        )
        text = f"{text}\n\n{tr('dialog.about.third_party')}"
        QMessageBox.about(self, tr("dialog.about.title", name=APP_NAME), text)

    def print_current_pdf(self) -> None:
        view = self.main_layout.current_pdf_view()
        if view is None:
            self.main_layout.status_bar.set_message(tr("status.print_no_pdf"))
            return
        source = self._resolve_print_target(view)
        if source is None:
            self.main_layout.status_bar.set_message(tr("status.print_no_pdf"))
            return
        self.main_layout.status_bar.set_message(tr("status.printing", path=source))
        result = print_pdf(source, self)
        if result == "printed":
            self.main_layout.status_bar.set_message(tr("status.printed", path=source))
        elif result == "cancelled":
            self.main_layout.status_bar.set_message(tr("status.print_cancelled"))
        else:
            self.main_layout.status_bar.set_message(tr("status.print_failed", path=source))

    def _resolve_print_target(self, view: QtWebView) -> Path | None:
        preview_name = self._tab_previews.get(id(view))
        if preview_name:
            staged = resolve_print_source(f"/{PREVIEW_DIR_NAME}/{preview_name}", STATIC_DIR)
            if staged is not None:
                return staged
        original = self._tab_sources.get(id(view))
        if original:
            return resolve_print_source(original)
        return None

    def save_as_current_pdf(self) -> None:
        view = self.main_layout.current_pdf_view()
        if view is None:
            self.main_layout.status_bar.set_message(tr("status.save_no_pdf"))
            return
        request_id = f"save-as-{id(view)}-{len(self._pending_save_as)}"
        self._pending_save_as[request_id] = id(view)
        self.main_layout.status_bar.set_message(tr("status.saving"))
        self.main_layout.save_as_pdf(view, request_id)
        logger.info("已请求另存 PDF")

    def _write_saved_as_pdf(self, request_id: str, encoded: str) -> None:
        view_key = self._pending_save_as.pop(request_id, None)
        if view_key is None:
            return
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            self.main_layout.status_bar.set_message(tr("status.save_failed", reason="bad-payload"))
            return
        source = self._tab_sources.get(view_key)
        default_name = Path(source).name if source else "document.pdf"
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            tr("dialog.save_as.title"),
            str(Path.home() / default_name),
            tr("dialog.open_file.pdf_filter"),
        )
        if not chosen:
            self.main_layout.status_bar.set_message(tr("status.save_cancelled"))
            return
        target = Path(chosen)
        try:
            save_pdf_bytes(target, data)
        except OSError as exc:
            logger.exception("PDF 另存失败：%s", target)
            self.main_layout.status_bar.set_message(tr("status.save_failed", reason=exc))
            QMessageBox.critical(
                self,
                tr("dialog.error_title"),
                tr("dialog.save.failed_message", path=target, error=exc),
            )
            return
        self.main_layout.status_bar.set_message(tr("status.saved", path=target))
        logger.info("PDF 已另存为：%s", target)

    def open_file(self) -> None:
        pdf_filter = tr("dialog.open_file.pdf_filter")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.open_file.title"),
            "",
            f"{pdf_filter} (*.pdf);;{all_filter} (*.*)",
        )
        if not chosen:
            self.main_layout.status_bar.set_message(tr("status.idle"))
            return
        self._open_pdf_path(chosen)

    def open_history_path(self, path: str) -> None:
        self._open_pdf_path(path)

    def open_merge_tab(self) -> None:
        holder: list[QtWebView] = []

        def merge_dispatcher(message: str) -> None:
            self._sender_view = holder[0]
            try:
                self.handle_ipc(message)
            finally:
                self._sender_view = None

        def merge_drop_handler(paths: list[str]) -> None:
            self._merge_add_dropped_files(holder[0], paths)

        title = tr("tab.merge")
        view = self.main_layout.open_html_tab(
            title,
            MERGE_PAGE,
            dispatcher=merge_dispatcher,
            drop_handler=merge_drop_handler,
        )
        holder.append(view)
        messages = {key: value for key, value in messages_for().items() if key.startswith("merge.")}
        payload = json.dumps(messages, ensure_ascii=False)
        script = f"window.applyI18n && window.applyI18n({payload});"
        view.when_loaded(self._run_merge_script(view, script))
        self.main_layout.status_bar.set_message(tr("status.merge_opened"))

    def _merge_add_dropped_files(self, view: QtWebView, paths: list[str]) -> None:
        entries: list[dict[str, str]] = []
        for path in paths:
            resolved = normalize_file_path(path)
            if resolved is None:
                continue
            name = Path(resolved).name
            entries.append({"path": str(resolved), "name": name})
        if not entries:
            self.main_layout.status_bar.set_message(tr("status.merge_need_files"))
            return
        logger.info("合并拖入 PDF：%d 个文件", len(entries))
        payload = json.dumps(entries, ensure_ascii=False)
        script = f"window.mergeAddFiles && window.mergeAddFiles({payload});"
        view.eval_js(script)
        self.main_layout.status_bar.set_message(tr("status.merge_dropped", count=len(entries)))

    def _run_merge_script(self, view: QtWebView, script: str) -> Callable[[], None]:
        def action() -> None:
            view.eval_js(script)

        return action

    def _pick_dir(self) -> str:
        return self._last_pick_dir

    def _remember_dir(self, chosen_paths: list[str] | str) -> None:
        if isinstance(chosen_paths, str):
            candidate = chosen_paths
        else:
            candidate = chosen_paths[0] if chosen_paths else ""
        if not candidate:
            return
        directory = str(Path(candidate).expanduser().resolve().parent)
        if directory == self._last_pick_dir:
            return
        self._last_pick_dir = directory
        try:
            self._config.set("last_pick_dir", directory)
        except OSError:
            logger.warning("保存上次选择目录失败：%s", directory)

    def _merge_pick_files(self) -> None:
        view = self._sender_view
        if view is None:
            return
        pdf_filter = tr("dialog.merge.pick_filter")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileNames(
            self,
            tr("dialog.merge.title"),
            self._pick_dir(),
            f"{pdf_filter} (*.pdf);;{all_filter} (*.*)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        entries = [{"path": path, "name": Path(path).name} for path in chosen]
        payload = json.dumps(entries, ensure_ascii=False)
        script = f"window.mergeAddFiles && window.mergeAddFiles({payload});"
        view.eval_js(script)

    def _merge_request(self, files: list[str]) -> None:
        view = self._sender_view
        if len(files) < 2:
            self.main_layout.status_bar.set_message(tr("status.merge_need_files"))
            if view is not None:
                self._merge_notify(view, {"ok": False, "error": tr("status.merge_need_files")})
            return
        default_name = tr("dialog.merge.save_default_name")
        pdf_filter = tr("dialog.merge.save_filter")
        target, _ = QFileDialog.getSaveFileName(
            self,
            tr("dialog.merge.save_title"),
            str(Path(files[0]).with_name(default_name)),
            f"{pdf_filter} (*.pdf)",
        )
        if not target:
            self.main_layout.status_bar.set_message(tr("status.save_cancelled"))
            if view is not None:
                self._merge_notify(view, {"ok": False, "cancelled": True})
            return
        if not target.lower().endswith(".pdf"):
            target += ".pdf"
        self.main_layout.status_bar.set_message(tr("status.merging"))
        try:
            merge_pdfs([Path(path) for path in files], Path(target))
        except MergeError as exc:
            logger.warning("合并失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.merge_failed", reason=str(exc)))
            if view is not None:
                self._merge_notify(view, {"ok": False, "error": str(exc)})
            return
        logger.info("PDF 已合并：%s", target)
        self.main_layout.status_bar.set_message(tr("status.merged", path=target))
        if view is not None:
            self._merge_notify(view, {"ok": True, "path": target})
        self._open_pdf_path(target)

    def _merge_notify(self, view: QtWebView, result: dict[str, object]) -> None:
        payload = json.dumps(result, ensure_ascii=False)
        script = f"window.mergeShowResult && window.mergeShowResult({payload});"
        view.eval_js(script)

    def open_split_tab(self) -> None:
        holder: list[QtWebView] = []

        def split_dispatcher(message: str) -> None:
            self._sender_view = holder[0]
            try:
                self.handle_ipc(message)
            finally:
                self._sender_view = None

        title = tr("tab.split")
        view = self.main_layout.open_html_tab(title, SPLIT_PAGE, dispatcher=split_dispatcher)
        holder.append(view)
        messages = {key: value for key, value in messages_for().items() if key.startswith("split.")}
        payload = json.dumps(messages, ensure_ascii=False)
        script = f"window.applyI18n && window.applyI18n({payload});"
        view.when_loaded(self._run_split_script(view, script))
        self.main_layout.status_bar.set_message(tr("status.split_opened"))

    def _run_split_script(self, view: QtWebView, script: str) -> Callable[[], None]:
        def action() -> None:
            view.eval_js(script)

        return action

    def _split_pick_file(self) -> None:
        view = self._sender_view
        if view is None:
            return
        pdf_filter = tr("dialog.split.pick_filter")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.split.title"),
            self._pick_dir(),
            f"{pdf_filter} (*.pdf);;{all_filter} (*.*)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        try:
            pages = probe_page_count(Path(chosen))
            size_bytes = Path(chosen).stat().st_size
        except SplitError as exc:
            logger.warning("读取待拆分 PDF 失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.split_failed", reason=str(exc)))
            self._split_notify(view, {"ok": False, "error": str(exc)})
            return
        except OSError as exc:
            logger.warning("读取待拆分 PDF 文件信息失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.split_failed", reason=str(exc)))
            self._split_notify(view, {"ok": False, "error": str(exc)})
            return
        info = {
            "path": chosen,
            "name": Path(chosen).name,
            "pages": pages,
            "size_bytes": size_bytes,
        }
        logger.info("已选择待拆分 PDF：%s（%d 页，%d 字节）", chosen, pages, size_bytes)
        payload = json.dumps(info, ensure_ascii=False)
        script = f"window.splitSetFile && window.splitSetFile({payload});"
        view.eval_js(script)

    def _split_request(
        self,
        path: str,
        mode: str,
        chunk_size: int = 0,
        ranges_text: str = "",
        size_text: str = "",
    ) -> None:
        view = self._sender_view
        if not path:
            self.main_layout.status_bar.set_message(tr("status.split_no_file"))
            if view is not None:
                self._split_notify(view, {"ok": False, "error": tr("status.split_no_file")})
            return
        source = normalize_file_path(path)
        if source is None:
            self.main_layout.status_bar.set_message(tr("status.split_no_file"))
            if view is not None:
                self._split_notify(view, {"ok": False, "error": tr("status.split_no_file")})
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            if view is not None:
                self._split_notify(view, {"ok": False, "error": tr("status.busy")})
            return
        max_bytes = 0
        jobs: list[tuple[int, int]] = []
        try:
            pages = probe_page_count(source)
            if mode == "size":
                max_bytes = parse_size(size_text)
            else:
                jobs = build_jobs(mode, pages, chunk_size, ranges_text)
        except SplitError as exc:
            logger.warning("拆分参数校验失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.split_failed", reason=str(exc)))
            if view is not None:
                self._split_notify(view, {"ok": False, "error": str(exc)})
            return
        self.main_layout.status_bar.set_message(tr("status.splitting"))

        def work(progress: ProgressFn) -> list[Path]:
            if mode == "size":
                return split_pdf_by_size(source, max_bytes, progress=progress)
            return split_pdf(source, jobs, progress=progress)

        def on_progress(current: int, total: int) -> None:
            self.main_layout.status_bar.set_message(
                tr("status.split_progress", current=current, total=total)
            )
            if view is not None:
                self._split_notify_progress(view, current, total)

        def on_done(outputs: list[Path]) -> None:
            directory = str(output_dir_for(source))
            logger.info("PDF 已拆分：%s -> %s（%d 个文件）", source, directory, len(outputs))
            self.main_layout.status_bar.set_message(
                tr("status.split_done", count=len(outputs), dir=directory)
            )
            if view is not None:
                self._split_notify(
                    view,
                    {"ok": True, "files": [str(item) for item in outputs], "dir": directory},
                )

        def on_error(exc: Exception) -> None:
            logger.warning("拆分失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.split_failed", reason=str(exc)))
            if view is not None:
                self._split_notify(view, {"ok": False, "error": str(exc)})

        self._jobs.start(
            work,
            on_done=on_done,
            on_error=on_error,
            on_progress=on_progress,
            label="split",
        )

    def _split_notify(self, view: QtWebView, result: dict[str, object]) -> None:
        payload = json.dumps(result, ensure_ascii=False)
        script = f"window.splitShowResult && window.splitShowResult({payload});"
        view.eval_js(script)

    def _split_notify_progress(self, view: QtWebView, current: int, total: int) -> None:
        script = f"window.splitShowProgress && window.splitShowProgress({current}, {total});"
        view.eval_js(script)

    def open_delete_tab(self) -> None:
        holder: list[QtWebView] = []

        def delete_dispatcher(message: str) -> None:
            self._sender_view = holder[0]
            try:
                self.handle_ipc(message)
            finally:
                self._sender_view = None

        title = tr("tab.delete")
        view = self.main_layout.open_html_tab(title, DELETE_PAGE, dispatcher=delete_dispatcher)
        holder.append(view)
        messages = {
            key: value for key, value in messages_for().items() if key.startswith("delete.")
        }
        payload = json.dumps(messages, ensure_ascii=False)
        script = f"window.applyI18n && window.applyI18n({payload});"
        view.when_loaded(self._run_split_script(view, script))
        self.main_layout.status_bar.set_message(tr("status.delete_opened"))

    def _delete_pick_file(self) -> None:
        view = self._sender_view
        if view is None:
            return
        pdf_filter = tr("dialog.delete.pick_filter")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.delete.title"),
            self._pick_dir(),
            f"{pdf_filter} (*.pdf);;{all_filter} (*.*)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        try:
            pages = probe_page_count(Path(chosen))
            size_bytes = Path(chosen).stat().st_size
        except (SplitError, OSError) as exc:
            logger.warning("读取待删除页的 PDF 失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.delete_failed", reason=str(exc)))
            self._delete_notify(view, {"ok": False, "error": str(exc)})
            return
        info = {
            "path": chosen,
            "name": Path(chosen).name,
            "pages": pages,
            "size_bytes": size_bytes,
        }
        logger.info("已选择待删除页的 PDF：%s（%d 页，%d 字节）", chosen, pages, size_bytes)
        payload = json.dumps(info, ensure_ascii=False)
        script = f"window.deleteSetFile && window.deleteSetFile({payload});"
        view.eval_js(script)

    def _delete_request(self, path: str, ranges_text: str) -> None:
        view = self._sender_view
        if not path:
            self.main_layout.status_bar.set_message(tr("status.delete_no_file"))
            if view is not None:
                self._delete_notify(view, {"ok": False, "error": tr("status.delete_no_file")})
            return
        source = normalize_file_path(path)
        if source is None:
            self.main_layout.status_bar.set_message(tr("status.delete_no_file"))
            if view is not None:
                self._delete_notify(view, {"ok": False, "error": tr("status.delete_no_file")})
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            if view is not None:
                self._delete_notify(view, {"ok": False, "error": tr("status.busy")})
            return
        self.main_layout.status_bar.set_message(tr("status.deleting"))

        def work(progress: ProgressFn) -> Path:
            progress(0, 1)
            target = delete_pages(source, ranges_text)
            progress(1, 1)
            return target

        def on_done(target: Path) -> None:
            logger.info("PDF 已删除指定页：%s -> %s", source, target)
            self.main_layout.status_bar.set_message(tr("status.delete_done", path=str(target)))
            if view is not None:
                self._delete_notify(view, {"ok": True, "path": str(target)})

        def on_error(exc: Exception) -> None:
            logger.warning("删除 PDF 页失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.delete_failed", reason=str(exc)))
            if view is not None:
                self._delete_notify(view, {"ok": False, "error": str(exc)})

        self._jobs.start(
            work,
            on_done=on_done,
            on_error=on_error,
            on_progress=None,
            label="delete",
        )

    def _delete_notify(self, view: QtWebView, result: dict[str, object]) -> None:
        payload = json.dumps(result, ensure_ascii=False)
        script = f"window.deleteShowResult && window.deleteShowResult({payload});"
        view.eval_js(script)

    def _on_files_dropped(self, paths: list[str]) -> None:
        if not paths:
            return
        logger.info("拖放打开 PDF：%d 个文件", len(paths))
        for path in paths:
            if self._find_open_view_by_path(path) is not None:
                logger.info("跳过已打开的 PDF：%s", path)
                continue
            self._open_pdf_path(path)

    def _find_open_view_by_path(self, raw_path: str) -> QtWebView | None:
        target = normalize_file_path(raw_path)
        if target is None:
            return None
        for view_id, source in self._tab_sources.items():
            resolved = normalize_file_path(source)
            if resolved is not None and resolved == target:
                view = self._find_view_by_id(view_id)
                if view is not None:
                    return view
        return None

    def _find_view_by_id(self, view_id: int) -> QtWebView | None:
        tab_bar = self.main_layout.tab_bar
        for index in range(tab_bar.count()):
            widget = tab_bar.widget(index)
            if isinstance(widget, QtWebView) and id(widget) == view_id:
                return widget
        return None

    def _open_pdf_path(self, raw_path: str) -> None:
        resolved = normalize_file_path(raw_path)
        if resolved is None or not is_pdf_file(resolved):
            self.main_layout.status_bar.set_message(tr("status.open_failed", path=raw_path))
            logger.warning("打开 PDF 失败：%s", raw_path)
            return
        if self._open_encrypted_pdf(resolved):
            return
        staged = self._preview.stage(resolved)
        if staged is None:
            self.main_layout.status_bar.set_message(tr("status.open_failed", path=raw_path))
            logger.warning("PDF 预览副本创建失败：%s", resolved)
            return
        name, relative_url = staged
        title = resolved.name or tr("tab.default_pdf_title")
        view = self.main_layout.open_pdf_tab(title, relative_url)
        self._tab_previews[id(view)] = name
        self._tab_sources[id(view)] = str(resolved)
        self.main_layout.status_bar.set_message(tr("status.opened", title=title))
        logger.info("已打开 PDF：%s", resolved)
        if self._history.record(str(resolved)):
            self._refresh_history()

    def _open_encrypted_pdf(self, source: Path) -> bool:
        try:
            encrypted = probe_encryption(source)
        except CryptoError as exc:
            logger.warning("加密检测失败：%s", exc)
            return False
        if not encrypted:
            return False
        self._request_password(source, incorrect=False)
        return True

    def _request_password(self, source: Path, incorrect: bool) -> None:
        password = ask_password(self, source.name, incorrect=incorrect)
        if password is None:
            self.main_layout.status_bar.set_message(tr("status.idle"))
            logger.info("用户取消输入密码：%s", source)
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            return
        self.main_layout.status_bar.set_message(tr("status.decrypting"))

        def work(_progress: ProgressFn) -> Path:
            staged = self._preview.new_target()
            return decrypt_to_file(source, staged, password)

        def on_done(decrypted: Path) -> None:
            self._load_pdf_preview(decrypted, source)
            if self._history.record(str(source)):
                self._refresh_history()

        def on_error(exc: Exception) -> None:
            if isinstance(exc, PasswordIncorrectError):
                logger.warning("PDF 密码错误：%s", source)
                self.main_layout.status_bar.set_message(tr("status.idle"))
                self._request_password(source, incorrect=True)
                return
            logger.warning("PDF 解密失败：%s", exc)
            QMessageBox.critical(self, tr("dialog.error_title"), str(exc))
            self.main_layout.status_bar.set_message(tr("status.idle"))

        self._jobs.start(work, on_done=on_done, on_error=on_error, label="decrypt")

    def _current_pdf_source(self) -> tuple[object, Path] | None:
        view = self.main_layout.current_pdf_view()
        if view is None:
            self.main_layout.status_bar.set_message(tr("dialog.file_menu.no_pdf"))
            logger.debug("操作被忽略：当前标签不是 PDF")
            return None
        raw = self._tab_sources.get(id(view))
        if not raw:
            self.main_layout.status_bar.set_message(tr("dialog.file_menu.no_pdf"))
            return None
        return view, Path(raw)

    def remove_password_current(self) -> None:
        target = self._current_pdf_source()
        if target is None:
            return
        view, source = target
        try:
            encrypted = probe_encryption(source)
        except CryptoError as exc:
            QMessageBox.critical(self, tr("dialog.error_title"), str(exc))
            return
        if not encrypted:
            QMessageBox.information(
                self,
                tr("dialog.remove_password.title"),
                tr("dialog.remove_password.not_encrypted"),
            )
            return
        incorrect = False
        password: str | None = None
        while True:
            password = ask_password(
                self,
                source.name,
                incorrect=incorrect,
                prompt_key="dialog.password.remove",
            )
            if password is None:
                self.main_layout.status_bar.set_message(tr("status.idle"))
                logger.info("用户取消清除密码：%s", source)
                return
            try:
                if verify_password(source, password):
                    break
            except CryptoError as exc:
                QMessageBox.critical(self, tr("dialog.error_title"), str(exc))
                return
            incorrect = True
        self._run_crypto_job(
            view,
            source,
            password,
            mode="remove",
            label="remove-password",
            done_key="dialog.remove_password.done",
            fail_key="status.remove_password_failed",
        )

    def encrypt_current(self) -> None:
        target = self._current_pdf_source()
        if target is None:
            return
        view, source = target
        try:
            encrypted = probe_encryption(source)
        except CryptoError as exc:
            QMessageBox.critical(self, tr("dialog.error_title"), str(exc))
            return
        if encrypted:
            QMessageBox.information(
                self,
                tr("dialog.encrypt.title"),
                tr("dialog.encrypt.already_encrypted"),
            )
            return
        password = ask_password(
            self,
            source.name,
            prompt_key="dialog.password.set",
            confirm=True,
        )
        if password is None:
            self.main_layout.status_bar.set_message(tr("status.idle"))
            logger.info("用户取消加密：%s", source)
            return
        self._run_crypto_job(
            view,
            source,
            password,
            mode="encrypt",
            label="encrypt",
            done_key="dialog.encrypt.done",
            fail_key="status.encrypt_failed",
        )

    def _run_crypto_job(
        self,
        view: object,
        source: Path,
        password: str,
        *,
        mode: str,
        label: str,
        done_key: str,
        fail_key: str,
    ) -> None:
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            return
        self.main_layout.status_bar.set_message(tr("status.saving"))
        preview_name = self._tab_previews.get(id(view))
        title = (
            tr("dialog.encrypt.title") if mode == "encrypt" else tr("dialog.remove_password.title")
        )

        def work(_progress: ProgressFn) -> Path:
            if mode == "encrypt":
                encrypt_in_place(source, password)
            else:
                remove_password_in_place(source, password)
            if preview_name:
                dest = self._preview.target_for(preview_name)
                decrypt_to_file(source, dest, password)
                return dest
            return source

        def on_done(result: Path) -> None:
            if preview_name and view is not None:
                reload_view = getattr(self.main_layout, "reload_pdf_view", None)
                if callable(reload_view):
                    reload_view(view)
            self.main_layout.status_bar.set_message(tr(done_key, path=source))
            QMessageBox.information(self, title, tr(done_key, path=source))
            logger.info("%s 完成：%s", title, source)

        def on_error(exc: Exception) -> None:
            logger.warning("%s 失败：%s", title, exc)
            self.main_layout.status_bar.set_message(tr(fail_key, reason=str(exc)))
            QMessageBox.critical(self, tr("dialog.error_title"), str(exc))

        self._jobs.start(work, on_done=on_done, on_error=on_error, label=label)

    def _load_pdf_preview(
        self, preview_path: Path | str, source_path: Path | str | None = None
    ) -> None:
        resolved_preview = normalize_file_path(preview_path)
        if resolved_preview is None:
            return
        resolved_source = source_path if source_path is not None else resolved_preview
        relative_url = self._preview.relative_url(resolved_preview.name)
        title = Path(resolved_source).name or tr("tab.default_pdf_title")
        view = self.main_layout.open_pdf_tab(title, relative_url)
        self._tab_previews[id(view)] = resolved_preview.name
        self._tab_sources[id(view)] = str(resolved_source)
        self.main_layout.status_bar.set_message(tr("status.opened", title=title))
        logger.info("已打开 PDF：%s", resolved_source)

    def close_current_tab(self) -> None:
        self.main_layout.tab_bar.close_current_tab()
        self.main_layout.status_bar.set_message(tr("status.idle"))

    def _on_tab_closed(self, view: QtWebView | None) -> None:
        if view is None:
            return
        name = self._tab_previews.pop(id(view), None)
        self._tab_sources.pop(id(view), None)
        if name is not None:
            self._preview.remove(name)

    def close_all_tabs(self) -> None:
        self.main_layout.tab_bar.close_all()
        for name in self._tab_previews.values():
            self._preview.remove(name)
        self._tab_previews.clear()
        self._tab_sources.clear()
        self._pending_saves.clear()

    def handle_ipc(self, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            self.main_layout.status_bar.set_message(tr("status.ipc_invalid"))
            return
        msg_type = payload.get("type") if isinstance(payload, dict) else None
        if not isinstance(msg_type, str):
            return
        if msg_type == "open":
            self.open_file()
            return
        if msg_type == "open-history":
            path = payload.get("path") if isinstance(payload, dict) else None
            if isinstance(path, str) and path:
                self.open_history_path(path)
                return
        if msg_type == "doc-loaded":
            page_count = payload.get("pageCount") if isinstance(payload, dict) else None
            if isinstance(page_count, int) and page_count > 0:
                self.main_layout.status_bar.set_message(tr("status.doc_loaded", count=page_count))
                return
        if msg_type == "open-failed":
            reason = payload.get("reason") if isinstance(payload, dict) else None
            if isinstance(reason, str) and reason:
                self.main_layout.status_bar.set_message(tr("status.pdf_open_failed", reason=reason))
                return
        if msg_type == "save-result":
            if isinstance(payload, dict):
                request_id = payload.get("requestId")
                encoded = payload.get("base64")
                if isinstance(request_id, str) and isinstance(encoded, str):
                    self._write_saved_pdf(request_id, encoded)
                    return
        if msg_type == "save-request":
            self.save_current_pdf()
            return
        if msg_type == "save-as-request":
            self.save_as_current_pdf()
            return
        if msg_type == "save-as-result":
            if isinstance(payload, dict):
                request_id = payload.get("requestId")
                encoded = payload.get("base64")
                if isinstance(request_id, str) and isinstance(encoded, str):
                    self._write_saved_as_pdf(request_id, encoded)
                    return
        if msg_type == "save-failed":
            if isinstance(payload, dict):
                request_id = payload.get("requestId")
                reason = payload.get("reason")
                if isinstance(request_id, str) and isinstance(reason, str):
                    self._pending_saves.pop(request_id, None)
                    self._pending_save_as.pop(request_id, None)
                    self._pending_save_cipher.pop(request_id, None)
                    self.main_layout.status_bar.set_message(tr("status.save_failed", reason=reason))
                    logger.warning("PDF 保存失败（%s）：%s", request_id, reason)
                    return
        if msg_type == "print":
            self.print_current_pdf()
            return
        if msg_type == "merge-pick-files":
            self._merge_pick_files()
            return
        if msg_type == "merge-request":
            files = payload.get("files") if isinstance(payload, dict) else None
            if isinstance(files, list) and all(isinstance(item, str) for item in files):
                self._merge_request(files)
            return
        if msg_type == "split-pick-file":
            self._split_pick_file()
            return
        if msg_type == "split-request":
            if isinstance(payload, dict):
                path = payload.get("path")
                mode = payload.get("mode")
                chunk = payload.get("chunk_size")
                ranges = payload.get("ranges")
                size = payload.get("size")
                chunk_value = chunk if isinstance(chunk, int) else 0
                ranges_value = ranges if isinstance(ranges, str) else ""
                size_value = size if isinstance(size, str) else ""
                if isinstance(path, str) and isinstance(mode, str):
                    self._split_request(path, mode, chunk_value, ranges_value, size_value)
                else:
                    logger.warning("拆分请求字段非法：%s", payload)
            return
        if msg_type == "delete-pick-file":
            self._delete_pick_file()
            return
        if msg_type == "delete-request":
            if isinstance(payload, dict):
                path = payload.get("path")
                ranges = payload.get("ranges")
                ranges_value = ranges if isinstance(ranges, str) else ""
                if isinstance(path, str):
                    self._delete_request(path, ranges_value)
                else:
                    logger.warning("删除页请求字段非法：%s", payload)
            return
        self.main_layout.status_bar.set_message(tr("status.ipc_unknown", type=msg_type))

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        logger.info("用户请求关闭窗口")
        self._jobs.wait_for_done()
        self._tab_previews.clear()
        self._preview.reset()
        event.accept()


def _set_windows_app_user_model_id() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PdfTool.DesktopApp.1")
    except OSError:
        logger.warning("设置 Windows AppUserModelID 失败，任务栏图标可能使用默认分组")


def run() -> None:
    setup_logging(LOG_DIR)
    logger.info("应用启动")
    register_scheme()
    app = QApplication(sys.argv)
    app.setApplicationName(tr("app.name"))
    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    _set_windows_app_user_model_id()
    exit_code = 0
    try:
        window = MainWindow(app)
        window.start()
        window.show()
        exit_code = app.exec()
    except Exception:  # noqa: BLE001 - 启动阶段异常须记录后再抛
        logger.exception("应用启动失败")
        raise
    finally:
        logger.info("应用退出")
        shutdown_logging()
    sys.exit(exit_code)


if __name__ == "__main__":
    run()
