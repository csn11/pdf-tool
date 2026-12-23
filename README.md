# PDF Tool

基于 **PySide6 + QtWebEngine（内嵌 Chromium）+ PDF.js + pypdf** 的桌面 PDF 工具。单窗口多标签架构，界面由本地 HTML/JS 渲染，PDF 编辑与文件处理由 Python 后端完成。

## 功能

- **浏览与标签**：多标签同时打开多个 PDF，本地预览、大纲、页面跳转、缩放、旋转、文本选择。
- **编辑**：高亮、自由文本、手绘、插入图片等标注工具（基于 PDF.js 编辑器）。
- **文件操作**：打开（`Ctrl+O`）、保存覆盖（`Ctrl+S`）、另存为（`Ctrl+Shift+S`）、打印（`Ctrl+P`）、刷新（`Ctrl+R`）。
- **工具**（菜单「工具」）：
  - **文件合并**：按所选顺序合并多个 PDF。
  - **文件拆分**：按页码范围或目标大小拆分，输出到指定目录。
  - **删除页**：输入如 `2-4,5-7,8-8,9` 的页码区间，删除对应页，其余保留；输出到源文件同目录并追加 `_D` 标识，同名时自动加 `_1`/`_2` 避免覆盖。
- **体验**：最近文件列表、语言切换（简体中文 / English）、日志与崩溃转储（`logs/`）。
- **文件选择**：各功能统一记忆「上一次选择文件的目录」，跨会话生效。

## 环境要求

- Python **3.9 及以上**（本项目开发与验证使用 3.13）。
- Windows 桌面环境（QtWebEngine 依赖 Chromium 运行时；默认 UI 字体为 `Microsoft YaHei UI`）。

## 安装

本项目统一使用标准库 `venv`，禁止使用 conda / pipenv / poetry 等其它环境工具。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

开发依赖（ruff / mypy / pytest / Pillow）：

```powershell
pip install -r requirements-dev.txt
```

## 第三方依赖：PDF.js

`static/pdfjs/` 为 **PDF.js 官方发行包（vendored，非本项目源码）**，运行程序所必需，但已在 `.gitignore` 中忽略（不进版本库）。

- 当前使用版本：**PDF.js 6.5.438**。
- 获取方式：从 [PDF.js Releases](https://github.com/mozilla/pdf.js/releases) 下载对应版本的发行包，解压后将其 `build/`、`web/` 等内容放入 `static/pdfjs/`，目录结构需保持：

```
static/pdfjs/
├── build/            # pdf.mjs、pdf.worker.mjs 等
├── web/              # cmaps、images、iccs、标准字体等资源
├── index.html
└── LICENSE
```

> 注：本项目的所有自定义行为均在 `static/app/` 适配层完成，**不修改 `static/pdfjs/` 下的任何文件**，以便随时替换为官方新版本。

## 运行

方式一：双击 `run.bat`（使用 `pythonw.exe` 无控制台启动，关闭应用窗口即退出进程）。

方式二：命令行：

```powershell
.\.venv\Scripts\python.exe main.py
```

## 质量门禁

配置见 `pyproject.toml`（ruff 行宽 100、目标版本 py310；mypy `ignore_missing_imports`）。改动 `.py` 后须全绿：

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy
```

## 项目结构

```
pdf-tool/
├── main.py                 # 应用入口：窗口装配、IPC 分发、文件选择、任务调度
├── config_store.py         # 设置持久化（config/settings.json）
├── file_manager.py         # 预览暂存、历史记录、路径规范化、保存
├── log_setup.py            # 日志与崩溃转储（faulthandler）
├── scheme_handler.py       # 自定义 scheme，安全提供本地静态资源
├── web_bridge.py           # QWebChannel 桥：Python ↔ 前端 IPC
├── pdf_print.py            # 打印（取打印源）
├── job_runner.py           # 后台任务：QThreadPool 单任务 + 进度回调
├── tools/                  # 业务能力（与 UI 解耦）
│   ├── common.py           # 公共：页码范围解析、唯一输出名等
│   ├── merge_service.py    # 合并
│   ├── split_service.py    # 拆分（按范围 / 按大小）
│   └── delete_service.py   # 删除页
├── layout/                 # PySide6 UI 层
│   ├── constants.py        # 版本、路径、页面常量
│   ├── main_layout.py      # 主布局与 HTML 标签页
│   ├── menu_bar.py         # 菜单（文件 / 设置 / 工具 / 帮助）
│   ├── status_bar.py / tab_bar.py / widgets.py / qt_web_view.py
│   └── lang/               # 国际化：zh_CN.py / en_US.py
├── static/                 # 前端资源（本地 HTML + 适配层）
│   ├── index.html / pdf_viewer.html / merge.html / split.html / delete.html
│   ├── app/                # 自有适配层（app_viewer.mjs、样式、图标、QWebChannel 引导）
│   └── pdfjs/              # PDF.js 发行包（第三方，不入库，见上文）
├── assets/                 # 应用图标 app.ico / app.png
├── config/                 # 运行时设置（settings.json 不入库）
├── logs/                   # 运行日志（不入库）
├── pyproject.toml          # ruff / mypy 配置
├── requirements.txt        # 运行依赖：PySide6、pypdf
├── requirements-dev.txt    # 开发依赖
├── run.bat                 # 无控制台启动脚本
└── LICENSE                 # Apache-2.0 许可证全文
```

## 架构要点

- **UI 与业务分离**：`layout/` 只做界面与协议转换；`tools/` 承载业务规则，不依赖 UI，便于单测与复用。
- **线程模型**：唯一后台入口 `job_runner`，使用 `QThreadPool` + `QRunnable`，同一时刻仅允许一个任务；后台线程绝不触碰 Qt 控件，结果通过信号槽回主线程。
- **前端桥接**：`web_bridge.py` 通过 QWebChannel 暴露 `window.__bridge.handleIpc(payload)`，后端按 `type` 分发；每类功能对应独立 HTML 页面，通过 `main_layout.open_html_tab` 打开。
- **资源安全**：`scheme_handler.py` 用自定义 scheme 提供本地资源，强制路径规范化与根校验，防目录逃逸。
- **公共能力复用**：页码范围解析、唯一输出命名等集中 `tools/common.py`，避免各业务重复实现。

## 许可证

Apache-2.0，完整文本见根目录 [LICENSE](LICENSE)（`APP_LICENSE` 常量为 `Apache-2.0`）。PDF.js 遵循其自身的 Apache-2.0 许可，详见 `static/pdfjs/LICENSE`。