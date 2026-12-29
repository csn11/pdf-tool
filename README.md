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
  - **增加水印**：支持文字/图片水印，可设位置、透明度、旋转角度、前景/背景、页面范围、字号与颜色。工具栏另有「添加水印」按钮，入口与菜单一致。
  - **OCR 文字识别**：为扫描版 PDF 生成可检索、可复制的文字层。已有可用文本层的页面直接跳过，仅对无文本层或乱码页渲染（`pypdfium2`）后经 `RapidOCR` 识别，并按坐标以不可见文字层写回副本（原始页面内容保持不变）。可调渲染精度（DPI）与最低置信度。输出位置由用户在运行时选择：点击「开始识别」后弹出「另存为」对话框，默认建议保存到源文件同目录的 `ocr/` 下（文件名追加 `_OCR`，同名自动加序号），也可改存到任意位置；不修改原文件。
  - **加密**：为当前 PDF 设置打开密码；**清除密码**：校验原密码后移除加密。
- **水印交互**：
  - 在已有 PDF 预览标签上使用时，水印面板以浮层嵌入当前标签；「返回」位于「清空」之前，运行按钮为「应用」，应用成功后自动关闭浮层回到 PDF 页面。
  - 在首页等非预览页面使用时，以独立标签页打开；若已有活动的 PDF 标签会自动带入该文件，否则需先「选择 PDF」再配置水印。
  - 两种入口语义统一为先行预览、用户主动保存才落盘：水印写入预览副本并刷新视图，不写回原文件；输出方式区域常驻提示「仅预览效果，不写入原文件」，需要持久化时使用「另存为」。
- **加密 PDF 支持**：打开、水印、拆分等入口遇到加密 PDF 会弹出密码输入框；密码错误时保持弹框并重新提示，直到输入正确或取消。校验通过后按预览标签 / 水印面板分别缓存密码（按归一化路径匹配），同一文件后续操作不再重复弹框。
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
│   ├── split_service.py    # 拆分（按范围 / 按大小）、页数探测（支持解密）
│   ├── delete_service.py   # 删除页
│   ├── watermark_service.py # 水印（文字/图片，加密 PDF 需密码）
│   ├── ocr_service.py      # OCR：文本层探测 / 渲染 / 识别 / 坐标换算 / 写回
│   ├── pdf_text_layer.py   # 公共：Type0 字体子集嵌入与不可见文字层写入
│   └── crypto_service.py   # 加密 / 清除密码 / 加密检测与密码校验
├── layout/                 # PySide6 UI 层
│   ├── constants.py        # 版本、路径、页面常量
│   ├── main_layout.py      # 主布局与 HTML 标签页（含水印浮层宿主）
│   ├── menu_bar.py         # 菜单（文件 / 设置 / 工具 / 帮助）
│   ├── status_bar.py / tab_bar.py / widgets.py / qt_web_view.py
│   └── lang/               # 国际化：zh_CN.py / en_US.py
├── static/                 # 前端资源（本地 HTML + 适配层）
│   ├── index.html / pdf_viewer.html / merge.html / split.html / delete.html
│   ├── watermark.html / watermark_overlay.html  # 水印独立页 / 标签内浮层
│   ├── ocr.html            # OCR 独立页
│   ├── app/                # 自有适配层（app_viewer.mjs、app_toolbar.css、样式、图标、QWebChannel 引导）
│   └── pdfjs/              # PDF.js 发行包（第三方，不入库，见上文）
├── assets/                 # 应用图标 app.ico / app.png
├── config/                 # 运行时设置（settings.json 不入库）
├── logs/                   # 运行日志（不入库）
├── pyproject.toml          # ruff / mypy 配置
├── requirements.txt        # 运行依赖：PySide6、pypdf、pypdfium2、RapidOCR、onnxruntime、NumPy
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
- **水印入口复用**：`watermark.html` 与 `watermark_overlay.html` 共享同一套 DOM 与业务脚本，仅初始化方式与按钮文案不同；浮层通过自定义 scheme 注入标签内，避免为两种入口维护两份逻辑。
- **OCR 与文字层复用**：`ocr_service.py` 负责「文本层探测 → 按需渲染 → 识别 → 坐标换算」，`pdf_text_layer.py` 抽取自水印的 CJK Type0 字体子集化与 CID 映射能力，统一写入不可见文字层（`3 Tr` 渲染模式 + `ToUnicode` 映射），保证中英文均可被 `extract_text()` 还原；文字层以追加内容流方式写入，不覆盖原页面内容。
- **密码缓存分层**：预览标签的解锁密码按标签缓存于 `_tab_ciphers`，独立水印页的密码按面板缓存于 `_watermark_ciphers`；页数探测统一走 `probe_page_count(path, password)`，加密文件在无缓存密码时弹框，避免同一文件重复输入。

## 许可证

Apache-2.0，完整文本见根目录 [LICENSE](LICENSE)（`APP_LICENSE` 常量为 `Apache-2.0`）。PDF.js 遵循其自身的 Apache-2.0 许可，详见 `static/pdfjs/LICENSE`。