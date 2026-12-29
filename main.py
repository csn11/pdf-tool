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
    OCR_PAGE,
    SPLIT_PAGE,
    STATIC_DIR,
    WATERMARK_OVERLAY_PAGE,
    WATERMARK_PAGE,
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
from tools.ocr_service import (
    OCR_DIR_NAME,
    OUTPUT_SUFFIX,
    OcrError,
    ocr_pdf,
)
from tools.ocr_service import resolve_font as ocr_resolve_font
from tools.split_service import (
    EncryptedPdfError,
    SplitError,
    build_jobs,
    output_dir_for,
    parse_size,
    probe_page_count,
    split_pdf,
    split_pdf_by_size,
)
from tools.watermark_service import (
    apply_watermark,
    default_font_config,
    list_common_fonts,
    resolve_common_font,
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
        self._tab_ciphers: dict[int, tuple[str, str]] = {}
        self._watermark_ciphers: dict[int, tuple[str, str]] = {}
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
            "watermark": self.open_watermark_tab,
            "ocr": self.open_ocr_tab,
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
        current = self.main_layout.current_pdf_view()
        if current is not None and self.main_layout.current_view_is_overlay():
            self.main_layout.reload_source_view(current)
            logger.info("已关闭水印面板浮层，返回 PDF 预览")
            return
        if self.main_layout.reload_current():
            self._refresh_history()
            logger.info("已重载当前标签页")

    def save_current_pdf(self) -> None:
        view = self.main_layout.current_pdf_view()
        if view is None:
            self.main_layout.status_bar.set_message(tr("status.save_no_pdf"))
            logger.debug("保存被忽略：当前标签不是 PDF")
            return
        if self.main_layout.is_overlay_host(view):
            self.main_layout.status_bar.set_message(tr("status.busy"))
            logger.debug("保存被忽略：当前标签处于水印面板浮层")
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

    def open_watermark_tab(self) -> None:
        host = self.main_layout.current_pdf_view()
        record = self._tab_previews.get(id(host)) if host is not None else None
        if host is not None and record is not None:
            self._open_watermark_overlay(host, record)
            return
        self._open_watermark_standalone()

    def _open_watermark_overlay(self, host: QtWebView, record: str) -> None:
        source = self._tab_sources.get(id(host))
        info = self._watermark_file_info(source) if source is not None else None
        payload = json.dumps(self._watermark_bootstrap(info), ensure_ascii=False)
        self.main_layout.register_overlay_host(host, record)
        view = self.main_layout.show_overlay_in_source(
            record, WATERMARK_OVERLAY_PAGE, payload, self._watermark_overlay_ipc
        )
        if view is None:
            self._open_watermark_standalone()
            return
        self.main_layout.status_bar.set_message(tr("status.watermark_opened"))

    def _open_watermark_standalone(self) -> None:
        holder: list[QtWebView] = []
        active_source = self._active_pdf_source()

        def watermark_dispatcher(message: str) -> None:
            self._sender_view = holder[0]
            try:
                self.handle_ipc(message)
            finally:
                self._sender_view = None

        view = self.main_layout.open_html_tab(
            tr("tab.watermark"), WATERMARK_PAGE, dispatcher=watermark_dispatcher
        )
        holder.append(view)
        script = self._watermark_init_script()

        if active_source:

            def after_init() -> None:
                view.eval_js(script)
                self._watermark_push_file(view, active_source)

            view.when_loaded(after_init)
        else:
            view.when_loaded(lambda: view.eval_js(script))
        self.main_layout.status_bar.set_message(tr("status.watermark_opened"))

    def _watermark_bootstrap(self, info: dict[str, Any] | None) -> dict[str, Any]:
        font_overrides = self._watermark_font_overrides()
        fonts = []
        for entry in list_common_fonts(font_overrides):
            font_key = str(entry.get("key", ""))
            fonts.append(
                {
                    "name": self._watermark_font_label(font_key, font_overrides),
                    "path": entry.get("path", ""),
                    "exists": entry.get("exists", False),
                }
            )
        default_font = _default_watermark_font()
        return {
            "i18n": {
                key: value for key, value in messages_for().items() if key.startswith("watermark.")
            },
            "fonts": fonts,
            "default": str(default_font) if default_font is not None else "",
            "file": info,
        }

    def _watermark_init_script(self) -> str:
        bootstrap = self._watermark_bootstrap(None)
        payload = json.dumps(bootstrap["i18n"], ensure_ascii=False)
        fonts_payload = json.dumps(
            {"fonts": bootstrap["fonts"], "default": bootstrap["default"]},
            ensure_ascii=False,
        )
        return (
            f"window.applyI18n && window.applyI18n({payload});"
            f"window.watermarkSetFonts && window.watermarkSetFonts({fonts_payload});"
        )

    def _watermark_overlay_ipc(self, message: str) -> None:
        view = self.main_layout.active_overlay_view()
        if view is None:
            return
        self._sender_view = view
        try:
            self.handle_ipc(message)
        finally:
            self._sender_view = None

    def _watermark_probe_pages(
        self,
        chosen: str,
        source_view: QtWebView | None,
        page_view: QtWebView | None = None,
    ) -> tuple[int, str] | None:
        password = self._cached_cipher_password(source_view, page_view, chosen)
        path = Path(chosen)
        try:
            return probe_page_count(path, password), password
        except EncryptedPdfError as exc:
            logger.debug("水印文件需要密码：%s（%s）", chosen, exc)
        except SplitError as exc:
            logger.warning("水印文件读取失败：%s（%s）", chosen, exc)
            return None
        key = self._cipher_key(chosen)
        incorrect = bool(password)
        while True:
            entered = ask_password(self, path.name, incorrect=incorrect)
            if not entered:
                return None
            try:
                pages = probe_page_count(path, entered)
            except EncryptedPdfError as exc:
                logger.warning("水印文件密码错误：%s（%s）", chosen, exc)
                incorrect = True
                continue
            except SplitError as exc:
                logger.warning("水印文件解密失败：%s（%s）", chosen, exc)
                return None
            self._store_cipher(source_view, page_view, key, entered)
            return pages, entered

    def _cipher_key(self, raw_path: str) -> str | None:
        resolved = normalize_file_path(raw_path)
        return str(resolved) if resolved is not None else None

    def _cached_cipher_password(
        self, source_view: QtWebView | None, page_view: QtWebView | None, raw_path: str
    ) -> str:
        if source_view is not None:
            cached = self._tab_cipher_password(source_view)
            if cached:
                return cached
        if page_view is not None:
            return self._watermark_page_cipher_password(page_view, raw_path)
        return ""

    def _store_cipher(
        self,
        source_view: QtWebView | None,
        page_view: QtWebView | None,
        key: str | None,
        password: str,
    ) -> None:
        if source_view is not None:
            raw = self._tab_sources.get(id(source_view))
            if raw is not None:
                self._tab_ciphers[id(source_view)] = (raw, password)
        if page_view is not None and key is not None:
            self._watermark_ciphers[id(page_view)] = (key, password)

    def _watermark_file_info(self, chosen: str) -> dict[str, Any] | None:
        view = self._find_open_view_by_path(chosen)
        previewed = view is not None
        probed = self._watermark_probe_pages(chosen, view)
        if probed is None:
            return None
        pages, _password = probed
        try:
            size_bytes = Path(chosen).stat().st_size
        except OSError as exc:
            logger.warning("读取待加水印的 PDF 失败：%s", exc)
            return None
        return {
            "path": chosen,
            "name": Path(chosen).name,
            "pages": pages,
            "size_bytes": size_bytes,
            "previewed": previewed,
        }

    def _active_pdf_source(self) -> str | None:
        view = self.main_layout.current_pdf_view()
        if view is None:
            return None
        return self._tab_sources.get(id(view))

    def _watermark_close(self) -> None:
        view = self._sender_view
        if view is None:
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            return
        self.main_layout.reload_source_view(view)
        self.main_layout.status_bar.set_message(tr("status.idle"))

    def open_ocr_tab(self) -> None:
        host = self.main_layout.current_pdf_view()
        record = self._tab_previews.get(id(host)) if host is not None else None
        if host is not None and record is not None:
            self._open_ocr_overlay(host, record)
            return
        self._open_ocr_standalone()

    def _open_ocr_overlay(self, host: QtWebView, record: str) -> None:
        source = self._tab_sources.get(id(host))
        info = self._ocr_file_info(source) if source is not None else None
        bootstrap = {
            "overlay": True,
            "i18n": {key: value for key, value in messages_for().items() if key.startswith("ocr.")},
            "file": info,
        }
        payload = json.dumps(bootstrap, ensure_ascii=False)
        self.main_layout.register_overlay_host(host, record)
        view = self.main_layout.show_overlay_in_source(
            record, OCR_PAGE, payload, self._ocr_overlay_ipc
        )
        if view is None:
            self._open_ocr_standalone()
            return
        self.main_layout.status_bar.set_message(tr("status.ocr_opened"))

    def _ocr_overlay_ipc(self, message: str) -> None:
        view = self.main_layout.active_overlay_view()
        if view is None:
            return
        self._sender_view = view
        try:
            self.handle_ipc(message)
        finally:
            self._sender_view = None

    def _open_ocr_standalone(self) -> None:
        holder: list[QtWebView] = []
        active_source = self._active_pdf_source()

        def ocr_dispatcher(message: str) -> None:
            self._sender_view = holder[0]
            try:
                self.handle_ipc(message)
            finally:
                self._sender_view = None

        view = self.main_layout.open_html_tab(tr("tab.ocr"), OCR_PAGE, dispatcher=ocr_dispatcher)
        holder.append(view)
        messages = json.dumps(
            {key: value for key, value in messages_for().items() if key.startswith("ocr.")},
            ensure_ascii=False,
        )

        def after_init() -> None:
            view.eval_js(f"window.applyI18n && window.applyI18n({messages});")
            if active_source:
                info = self._ocr_file_info(active_source)
                if info is not None:
                    payload = json.dumps(info, ensure_ascii=False)
                    view.eval_js(f"window.ocrSetFile && window.ocrSetFile({payload});")

        view.when_loaded(after_init)
        self.main_layout.status_bar.set_message(tr("status.ocr_opened"))

    def _ocr_file_info(self, chosen: str) -> dict[str, Any] | None:
        path = Path(chosen)
        try:
            pages = probe_page_count(path)
        except EncryptedPdfError:
            return {"path": chosen, "name": path.name, "pages": 0, "size": 0}
        except SplitError as exc:
            logger.warning("OCR 文件读取失败：%s（%s）", chosen, exc)
            return None
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return {"path": chosen, "name": path.name, "pages": pages, "size": size}

    def _ocr_pick_file(self) -> None:
        pdf_filter = tr("dialog.ocr.pick_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.ocr.title"),
            self._pick_dir(),
            f"{pdf_filter} (*.pdf)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        info = self._ocr_file_info(chosen)
        view = self._sender_view
        if view is None:
            return
        payload = json.dumps(info, ensure_ascii=False) if info is not None else "null"
        view.eval_js(f"window.ocrSetFile && window.ocrSetFile({payload});")

    def _ocr_notify(self, view: QtWebView, result: dict[str, object]) -> None:
        payload = json.dumps(result, ensure_ascii=False)
        view.eval_js(f"window.ocrShowResult && window.ocrShowResult({payload});")

    def _ocr_progress(self, view: QtWebView, value: int, total: int) -> None:
        view.eval_js(f"window.ocrShowProgress && window.ocrShowProgress({value}, {total});")

    def _ocr_request(self, params: dict[str, object]) -> None:
        view = self._sender_view
        path = params.get("path")
        if not isinstance(path, str) or not path:
            self.main_layout.status_bar.set_message(tr("status.ocr_no_file"))
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": tr("status.ocr_no_file")})
            return
        source = normalize_file_path(path)
        if source is None:
            self.main_layout.status_bar.set_message(tr("status.ocr_no_file"))
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": tr("status.ocr_no_file")})
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": tr("status.busy")})
            return

        dpi = _int_param(params, "dpi", 300)
        if dpi < 72 or dpi > 1200:
            dpi = 300
        min_confidence = _float_param(params, "min_confidence", 0.5)
        if min_confidence < 0.0:
            min_confidence = 0.0
        elif min_confidence > 1.0:
            min_confidence = 1.0

        suggested_dir = source.parent / OCR_DIR_NAME
        suggested_name = f"{source.stem}{OUTPUT_SUFFIX}{source.suffix}"
        chosen_dest, _ = QFileDialog.getSaveFileName(
            self,
            tr("dialog.ocr.save_title"),
            str(suggested_dir / suggested_name),
            f"{tr('dialog.ocr.save_filter')} (*.pdf)",
        )
        if not chosen_dest:
            self.main_layout.status_bar.set_message(tr("status.ocr_canceled"))
            if view is not None:
                canceled = tr("status.ocr_canceled")
                self._ocr_notify(view, {"ok": False, "error": canceled, "canceled": True})
            return
        dest = Path(chosen_dest)
        if not dest.name.lower().endswith(".pdf"):
            dest = dest.with_name(dest.name + ".pdf")
        if dest.expanduser().resolve() == source.resolve():
            message = tr("dialog.ocr.same_as_source")
            self.main_layout.status_bar.set_message(message)
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": message})
            return

        try:
            ocr_resolve_font()
        except OcrError as exc:
            message = str(exc)
            self.main_layout.status_bar.set_message(tr("status.ocr_failed", reason=message))
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": message})
            return

        password = ""
        try:
            encrypted = probe_encryption(source)
        except CryptoError as exc:
            self.main_layout.status_bar.set_message(tr("status.ocr_failed", reason=str(exc)))
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": str(exc)})
            return
        if encrypted and not password:
            incorrect = False
            while True:
                entered = ask_password(self, source.name, incorrect=incorrect)
                if not entered:
                    if view is not None:
                        canceled = tr("watermark.status_canceled")
                        self._ocr_notify(view, {"ok": False, "error": canceled, "canceled": True})
                    return
                try:
                    if verify_password(source, entered):
                        password = entered
                        break
                except CryptoError as exc:
                    if view is not None:
                        self._ocr_notify(view, {"ok": False, "error": str(exc)})
                    return
                logger.warning("OCR 密码错误：%s", source)
                incorrect = True

        self.main_layout.status_bar.set_message(tr("status.ocr_running"))

        def ocr_work(progress: ProgressFn) -> Path:
            progress(0, 1)
            return ocr_pdf(
                source,
                dest=dest,
                dpi=dpi,
                min_confidence=min_confidence,
                progress=progress,
                password=password,
            )

        def on_progress(current: int, total: int) -> None:
            if view is not None:
                self._ocr_progress(view, current, total)

        def ocr_done(target: Path) -> None:
            logger.info("OCR 完成：%s -> %s", source, target)
            self.main_layout.status_bar.set_message(tr("status.ocr_done", path=str(target)))
            if view is not None:
                self._ocr_notify(view, {"ok": True, "path": str(target)})

        def ocr_error(exc: Exception) -> None:
            logger.warning("OCR 失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.ocr_failed", reason=str(exc)))
            if view is not None:
                self._ocr_notify(view, {"ok": False, "error": str(exc)})

        self._jobs.start(
            ocr_work,
            on_done=ocr_done,
            on_error=ocr_error,
            on_progress=on_progress,
            label="ocr",
        )

    def _ocr_close(self) -> None:
        view = self._sender_view
        if view is None:
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            return
        if view.is_embedded():
            self.main_layout.reload_source_view(view)
        self.main_layout.status_bar.set_message(tr("status.idle"))

    def _watermark_font_overrides(self) -> dict[str, object]:
        raw = self._config.get("watermark_fonts")
        if isinstance(raw, dict):
            return raw
        defaults = default_font_config()
        self._config.set("watermark_fonts", defaults)
        return dict(defaults)

    def _watermark_font_label(self, font_key: str, overrides: dict[str, object]) -> str:
        i18n_key = f"watermark.font.name.{font_key}"
        label = tr(i18n_key)
        if label != i18n_key:
            return label
        raw = overrides.get(font_key)
        if isinstance(raw, dict):
            custom = raw.get("label")
            if isinstance(custom, str) and custom:
                return custom
        return font_key

    def _watermark_pick_file(self) -> None:
        view = self._sender_view
        if view is None:
            return
        pdf_filter = tr("dialog.watermark.pick_filter")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.watermark.title"),
            self._pick_dir(),
            f"{pdf_filter} (*.pdf);;{all_filter} (*.*)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        self._watermark_push_file(view, chosen)

    def _watermark_push_file(self, view: QtWebView, chosen: str) -> None:
        source_view = self._find_open_view_by_path(chosen)
        previewed = source_view is not None
        probed = self._watermark_probe_pages(chosen, source_view, view)
        if probed is None:
            logger.warning("无法读取待加水印的 PDF：%s", chosen)
            message = tr("watermark.status_read_failed")
            self.main_layout.status_bar.set_message(message)
            self._watermark_notify(view, {"ok": False, "error": message, "canceled": True})
            return
        pages, _password = probed
        try:
            size_bytes = Path(chosen).stat().st_size
        except OSError as exc:
            logger.warning("读取待加水印的 PDF 失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.watermark_failed", reason=str(exc)))
            self._watermark_notify(view, {"ok": False, "error": str(exc)})
            return
        resolved = self._cipher_key(chosen)
        info = {
            "path": resolved if resolved is not None else chosen,
            "name": Path(chosen).name,
            "pages": pages,
            "size_bytes": size_bytes,
            "previewed": previewed,
        }
        logger.info(
            "已选择待加水印的 PDF：%s（%d 页，%d 字节，预览模式=%s）",
            chosen,
            pages,
            size_bytes,
            previewed,
        )
        payload = json.dumps(info, ensure_ascii=False)
        script = f"window.watermarkSetFile && window.watermarkSetFile({payload});"
        view.eval_js(script)

    def _watermark_pick_image(self) -> None:
        view = self._sender_view
        if view is None:
            return
        image_filter = tr("dialog.watermark.image_filter")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("dialog.watermark.image_title"),
            self._pick_dir(),
            f"{image_filter} (*.png *.jpg *.jpeg *.bmp *.gif);;{all_filter} (*.*)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        logger.info("已选择水印图片：%s", chosen)
        payload = json.dumps({"path": chosen, "name": Path(chosen).name}, ensure_ascii=False)
        script = f"window.watermarkSetImage && window.watermarkSetImage({payload});"
        view.eval_js(script)

    def _watermark_pick_font(self) -> None:
        view = self._sender_view
        if view is None:
            return
        font_filter = tr("watermark.font_label")
        all_filter = tr("dialog.open_file.all_filter")
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            tr("watermark.font_pick"),
            self._pick_dir(),
            f"{font_filter} (*.ttf *.otf *.ttc);;{all_filter} (*.*)",
        )
        if not chosen:
            return
        self._remember_dir(chosen)
        logger.info("已选择水印字体：%s", chosen)
        payload = json.dumps({"path": chosen, "name": Path(chosen).name}, ensure_ascii=False)
        script = f"window.watermarkSetFont && window.watermarkSetFont({payload});"
        view.eval_js(script)

    def _watermark_request(self, params: dict[str, object]) -> None:
        view = self._sender_view
        path = params.get("path")
        if not isinstance(path, str) or not path:
            self.main_layout.status_bar.set_message(tr("status.watermark_no_file"))
            if view is not None:
                self._watermark_notify(view, {"ok": False, "error": tr("status.watermark_no_file")})
            return
        source = normalize_file_path(path)
        if source is None:
            self.main_layout.status_bar.set_message(tr("status.watermark_no_file"))
            if view is not None:
                self._watermark_notify(view, {"ok": False, "error": tr("status.watermark_no_file")})
            return
        if self._jobs.is_busy():
            self.main_layout.status_bar.set_message(tr("status.busy"))
            if view is not None:
                self._watermark_notify(view, {"ok": False, "error": tr("status.busy")})
            return

        mode = _str_param(params, "mode")
        text = _str_param(params, "text")
        image = _str_param(params, "image")
        position = _str_param(params, "position")
        opacity = _str_param(params, "opacity")
        rotation = _int_param(params, "rotation", 0)
        layer = _str_param(params, "layer")
        ranges_text = _str_param(params, "ranges")
        font_file = _str_param(params, "font")
        font_size = _float_param(params, "font_size", 36.0)
        color_raw = _str_param(params, "color")
        color = (0.5, 0.5, 0.5)
        if color_raw.startswith("#") and len(color_raw) == 7:
            try:
                color = (
                    int(color_raw[1:3], 16) / 255.0,
                    int(color_raw[3:5], 16) / 255.0,
                    int(color_raw[5:7], 16) / 255.0,
                )
            except ValueError:
                color = (0.5, 0.5, 0.5)
        overwrite = bool(params.get("overwrite"))
        bold = bool(params.get("bold"))
        italic = bool(params.get("italic"))
        underline = bool(params.get("underline"))

        if mode == "text":
            if not text.strip():
                self.main_layout.status_bar.set_message(tr("status.watermark_no_file"))
                if view is not None:
                    self._watermark_notify(
                        view, {"ok": False, "error": tr("watermark.status_need_text")}
                    )
                return
            font_path: Path | None = None
            if font_file:
                candidate = Path(font_file)
                if candidate.is_file():
                    font_path = candidate
                else:
                    font_path = resolve_common_font(font_file, self._watermark_font_overrides())
            else:
                font_path = _default_watermark_font()
            if font_path is None:
                message = tr("watermark.status_font_missing")
                self.main_layout.status_bar.set_message(message)
                if view is not None:
                    self._watermark_notify(view, {"ok": False, "error": message})
                return
        else:
            if not image:
                if view is not None:
                    self._watermark_notify(
                        view, {"ok": False, "error": tr("watermark.status_need_image")}
                    )
                return
            font_path = None
            text = ""

        want_preview = bool(params.get("preview_mode"))
        preview_view = self._find_open_view_by_path(str(source))
        preview_name: str | None = None
        if preview_view is not None:
            preview_name = self._tab_previews.get(id(preview_view))
        preview_mode = want_preview and preview_view is not None and preview_name is not None
        if want_preview and not preview_mode:
            message = tr("watermark.status_not_previewed")
            self.main_layout.status_bar.set_message(message)
            if view is not None:
                self._watermark_notify(view, {"ok": False, "error": message})
            return

        password = self._cached_cipher_password(preview_view, view, str(source))
        try:
            encrypted = probe_encryption(source)
        except CryptoError as exc:
            self.main_layout.status_bar.set_message(tr("status.watermark_failed", reason=str(exc)))
            if view is not None:
                self._watermark_notify(view, {"ok": False, "error": str(exc)})
            return
        if encrypted and not password:
            incorrect = False
            while True:
                entered = ask_password(self, source.name, incorrect=incorrect)
                if not entered:
                    if view is not None:
                        self._watermark_notify(
                            view,
                            {
                                "ok": False,
                                "error": tr("watermark.status_canceled"),
                                "canceled": True,
                            },
                        )
                    return
                try:
                    if verify_password(source, entered):
                        password = entered
                        self._store_cipher(
                            preview_view, view, self._cipher_key(str(source)), entered
                        )
                        break
                except CryptoError as exc:
                    if view is not None:
                        self._watermark_notify(view, {"ok": False, "error": str(exc)})
                    return
                logger.warning("水印密码错误：%s", source)
                incorrect = True

        dest: Path | None = None
        if preview_mode and preview_name is not None:
            dest = self._preview.target_for(preview_name)
        elif overwrite:
            dest = source
        else:
            suggested = str(source.with_name(f"{source.stem}-watermark{source.suffix}"))
            chosen_dest, _ = QFileDialog.getSaveFileName(
                self,
                tr("dialog.watermark.title"),
                suggested,
                f"{tr('dialog.watermark.pick_filter')} (*.pdf)",
            )
            if not chosen_dest:
                if view is not None:
                    self._watermark_notify(
                        view,
                        {"ok": False, "error": tr("watermark.status_canceled"), "canceled": True},
                    )
                return
            dest = Path(chosen_dest)

        self.main_layout.status_bar.set_message(tr("status.watermarking"))

        def work(progress: ProgressFn) -> Path:
            progress(0, 1)
            target = apply_watermark(
                source,
                dest=dest,
                ranges_text=ranges_text,
                position=position,
                opacity=opacity,
                rotation=rotation,
                layer=layer,
                text=text,
                font_path=font_path,
                font_size=font_size,
                color=color,
                image_path=Path(image) if (mode != "text" and image) else None,
                bold=bold,
                italic=italic,
                underline=underline,
                password=password,
            )
            progress(1, 1)
            return target

        def on_done(target: Path) -> None:
            if preview_mode and preview_view is not None:
                reload_view = getattr(self.main_layout, "reload_pdf_view", None)
                if callable(reload_view):
                    reload_view(preview_view)
                self.main_layout.status_bar.set_message(tr("status.watermark_preview_done"))
                logger.info("水印已应用到预览副本：%s（原文件未改动：%s）", target, source)
                if view is not None:
                    self._watermark_notify(
                        view,
                        {
                            "ok": True,
                            "previewed": True,
                            "path": str(source),
                            "message": tr("watermark.preview_done_message"),
                        },
                    )
                return
            logger.info("PDF 已添加水印：%s -> %s", source, target)
            self.main_layout.status_bar.set_message(tr("status.watermark_done", path=str(target)))
            if view is not None:
                self._watermark_notify(view, {"ok": True, "path": str(target)})

        def on_error(exc: Exception) -> None:
            logger.warning("添加水印失败：%s", exc)
            self.main_layout.status_bar.set_message(tr("status.watermark_failed", reason=str(exc)))
            if view is not None:
                self._watermark_notify(view, {"ok": False, "error": str(exc)})

        self._jobs.start(
            work,
            on_done=on_done,
            on_error=on_error,
            on_progress=None,
            label="watermark",
        )

    def _watermark_notify(self, view: QtWebView, result: dict[str, object]) -> None:
        payload = json.dumps(result, ensure_ascii=False)
        script = f"window.watermarkShowResult && window.watermarkShowResult({payload});"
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

    def _remember_tab_cipher(self, preview_name: str, source: Path, password: str) -> None:
        for view_id, name in self._tab_previews.items():
            if name == preview_name:
                self._tab_ciphers[view_id] = (str(source), password)

    def _tab_cipher_password(self, view: QtWebView) -> str:
        raw = self._tab_sources.get(id(view))
        entry = self._tab_ciphers.get(id(view))
        if raw is None or entry is None:
            return ""
        return entry[1] if entry[0] == raw else ""

    def _watermark_page_cipher_password(self, view: QtWebView, path: str) -> str:
        entry = self._watermark_ciphers.get(id(view))
        key = self._cipher_key(path)
        if entry is None or key is None:
            return ""
        return entry[1] if entry[0] == key else ""

    def _forget_tab_cipher(self, view_id: int) -> None:
        self._tab_ciphers.pop(view_id, None)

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
        self._tab_ciphers.pop(id(view), None)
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
            self._remember_tab_cipher(decrypted.name, source, password)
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
        if self.main_layout.is_overlay_host(view):
            self.main_layout.status_bar.set_message(tr("status.busy"))
            logger.debug("操作被忽略：当前标签处于水印面板浮层")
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
        self.main_layout.forget_overlay_view(view)
        name = self._tab_previews.pop(id(view), None)
        self._tab_sources.pop(id(view), None)
        self._tab_ciphers.pop(id(view), None)
        self._watermark_ciphers.pop(id(view), None)
        if name is not None:
            self._preview.remove(name)

    def close_all_tabs(self) -> None:
        self.main_layout.tab_bar.close_all()
        for name in self._tab_previews.values():
            self._preview.remove(name)
        self._tab_previews.clear()
        self._tab_sources.clear()
        self._tab_ciphers.clear()
        self._watermark_ciphers.clear()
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
        if msg_type == "watermark":
            self.open_watermark_tab()
            return
        if msg_type == "ocr":
            self.open_ocr_tab()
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
        if msg_type == "ocr-pick-file":
            self._ocr_pick_file()
            return
        if msg_type == "ocr-close":
            self._ocr_close()
            return
        if msg_type == "ocr-request":
            if isinstance(payload, dict):
                self._ocr_request(payload)
            else:
                logger.warning("OCR 请求字段非法：%s", payload)
            return
        if msg_type == "watermark-pick-file":
            self._watermark_pick_file()
            return
        if msg_type == "watermark-close":
            self._watermark_close()
            return
        if msg_type == "watermark-pick-image":
            self._watermark_pick_image()
            return
        if msg_type == "watermark-pick-font":
            self._watermark_pick_font()
            return
        if msg_type == "watermark-request":
            if isinstance(payload, dict):
                self._watermark_request(payload)
            else:
                logger.warning("水印请求字段非法：%s", payload)
            return
        self.main_layout.status_bar.set_message(tr("status.ipc_unknown", type=msg_type))

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        logger.info("用户请求关闭窗口")
        self._jobs.wait_for_done()
        self._tab_previews.clear()
        self._tab_ciphers.clear()
        self._watermark_ciphers.clear()
        self._preview.reset()
        event.accept()


def _str_param(params: dict[str, object], key: str) -> str:
    value = params.get(key)
    return value if isinstance(value, str) else ""


def _int_param(params: dict[str, object], key: str, default: int) -> int:
    value = params.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _float_param(params: dict[str, object], key: str, default: float) -> float:
    value = params.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _default_watermark_font() -> Path | None:
    candidates = [
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simsun.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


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
