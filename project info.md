# 项目说明：PySide6 + QtWebEngine（内嵌 Chromium）+ PDF.js + pypdf

最后更新：2026-12-21（从 Tkinter + tkwry 体系整体迁移到 PySide6 + QtWebEngine，替代早期设计稿）

## 〇、迁移背景（为什么从 tkwry 换到 QtWebEngine）

原方案（Tkinter + `tkwry`）在 **WebView2 原生初始化期（`_core.pyd` 的 Rust/PyO3 边界）** 遇到可复现的原生崩溃（GIL 状态不一致、段错误），纯应用层时序规避无法根治。经评估（pywebview 架构不兼容、tkwebview2 已归档停更、tkwry 无成熟替代），**选择 PySide6 + QtWebEngine（Qt 官方维护的 Chromium 内嵌）**，保住「单主窗口 + 多标签 + Tk 内嵌式 WebView」的产品形态，并有极大概率从根上消除该原生崩溃。

**迁移原则**：
- **复用**：`static/`（PDF.js 与首页，零修改）、`pypdf` 文档操作、路径/配置/日志等业务无关层原则上保留（按职责迁移）。
- **重写**：所有 UI 展示层（原 `layout/*`）、应用编排与事件模型（原基于 Tk `after`/`threading` + `_ui_queue` 的模型改为 Qt `QTimer`/`QThread`/信号槽）。

## 一、协议与第三方许可

| 组件 | 许可 |
|---|---|
| 本项目 | Apache-2.0（全文见 `license.txt`） |
| PySide6 | LGPL-3.0（动态链接，可自由分发，无强 Copyleft 传染） |
| QtWebEngine（随 PySide6 提供） | LGPL-3.0 + Chromium 第三方许可 |
| PDF.js | Apache-2.0 |
| pypdf | BSD-3-Clause |
| Pillow（仅开发依赖） | MIT-CMU |

**选型硬约束**：本项目统一使用 **PySide6（LGPL）**，**禁止改用 PyQt**（GPL/商业双许可，存在授权风险）。无强 Copyleft 依赖，无传染风险。

## 二、整体定位

**单主窗口一体化桌面 PDF 工具**。窗口自上而下：

```
┌─────────────────────────────────────────────────────────────────┐
│ 菜单栏（QMenuBar：文件 / 编辑 / 查看 / 工具 / 帮助）              │
├─────────────────────────────────────────────────────────────────┤
│ 工具栏（QToolBar：打开 / 合并 / 拆分 / 提取 / 旋转 / 搜索组）      │
├─────────────────────────────────────────────────────────────────┤
│ 标签页（QTabWidget：多文档切换、可关闭）                          │
│   ┌─────────────────────────────────────────────────────────┐   │
│   │  QWebEngineView → static/index.html                      │   │
│   │  PDF.js 渲染 / 搜索 / 大纲 / 文字选择 / 注释编辑           │   │
│   └─────────────────────────────────────────────────────────┘   │
├─────────────────────────────────────────────────────────────────┤
│ 状态栏（QStatusBar：提示 / 页码）                                 │
└─────────────────────────────────────────────────────────────────┘
```

## 三、核心设计决策

### 1. PDF.js 发布目录零修改
`static/pdfjs/` 是官方预构建包，**一个字节都不改**。应用自有入口为 `static/index.html`：

- 结构逐项复制官方 `viewer.html`，**保留全部原生 DOM id**（`editorHighlightButton`、`printButton`、`findInput` 等），因为 `viewer.mjs` 在 `getViewerConfiguration()` 中按 id 硬绑定，删节点会直接让编辑功能失效。
- 只调整资源引用路径（相对站点根，如 `pdfjs/web/viewer.css`），**不使用 `<base>`**——viewer.html 的 CSP 含 `base-uri 'none'`，`<base>` 会被静默丢弃。
- 脚本顺序不可乱：`pdfjs/build/pdf.mjs` → `pdfjs/web/viewer.mjs` → `app/app_viewer.mjs`。`viewer.mjs` 在模块顶层解构 `globalThis.pdfjsLib`，缺前者会抛 `AbortException` 解构错误。

### 2. 站点服务：自定义 URL Scheme（`qrc://` 风格）
QtWebEngine 内嵌页面通过 **`QWebEngineUrlSchemeHandler`** 提供对 `static/` 目录的访问，等价替代 tkwry 的 `https://tkwry.localhost/`：

- 注册自定义 scheme（如 `pdftool://`），把请求路径映射到 `static/` 下的文件，`index.html` 与 `pdfjs/` 处于同一命名空间。
- **必须做路径逃逸校验**：请求路径先规范化，确保解析后仍位于 `static/` 根内，禁任意跨目录读取。
- 需在 `QApplication` 创建**之前**通过 `QWebEngineUrlScheme` 注册并声明 flags（`SecureScheme` 等），否则内核不认。

### 3. Python ↔ JS 通信：QWebChannel（替代 tkwry IPC）
用 Qt 官方 **`QWebChannel`** 建立 Python ↔ JS 双向通道（比 tkwry 的 `ipc.postMessage` + `eval_js` 更结构化）：

- Python 侧暴露一个 `QObject`（带 `@Slot` 方法的桥对象），前端通过 `qwebchannel.js` 取得代理对象调用。
- JS → Python：调用桥对象的 Slot（如 `notifyDocLoaded(pageCount)`、`notifyPageChanged(page)`、`requestPassword()`、`saveResult(requestId, base64)`、`saveFailed(requestId, reason)`）。
- Python → JS：通过信号或 `page().runJavaScript(...)` 触发前端 `window.DesktopPdf`。

### 4. 编辑能力全在前端，Python 只管触发与落盘
PDF.js 的注释编辑（高亮、自由文本、绘图、图像）是纯前端行为；保存通过 `pdfDocument.saveDocument()` 生成带注释的新 PDF 二进制。Python 不持有任何编辑状态，只负责：

- 接收保存结果（base64 经 QWebChannel 回传）；
- 原子写盘（`pdf_service.write_bytes`，临时文件 + `replace()`）。

## 四、目录结构

```
pdf-tool/
├── main.py                    # 入口 + 编排：QApplication、QMainWindow、文档状态、桥、后台任务、关闭
├── pdf_service.py             # pypdf 封装（文档结构操作），不碰 UI
├── file_manager.py            # 路径校验、临时工作区、预览副本管理
├── scheme_handler.py          # QWebEngineUrlSchemeHandler：static/ 站点服务 + 路径逃逸校验
├── web_bridge.py              # QWebChannel 桥对象（QObject + Slot），IPC 单入口
├── layout/                    # 纯展示层（PySide6 控件），只暴露回调
│   ├── constants.py           # 路径与视觉常量的唯一事实来源
│   ├── main_window.py         # 顶层 QMainWindow 脚手架：菜单/工具栏/状态栏/QTabWidget
│   ├── tool_bar.py            # QToolBar（图标按钮 + 搜索组）
│   ├── menu_bar.py            # QMenuBar
│   ├── status_bar.py          # QStatusBar（提示 + 页码）
│   ├── doc_list.py            # 左侧文档列表
│   └── dialogs.py             # 复用对话框：密码、保存覆盖确认、错误提示
├── static/
│   ├── index.html             # 自有 viewer 入口（保留原生 id，仅改路径）
│   ├── app/
│   │   ├── app_viewer.mjs     # 生命周期监听 + window.DesktopPdf 桥 + QWebChannel 连接
│   │   ├── app_toolbar.css    # 原生按钮重新配色
│   │   └── icons/             # 预渲染 PNG 图标
│   └── pdfjs/                 # 官方发布包，零修改
│       ├── build/             # pdf.mjs / pdf.worker.mjs
│       └── web/               # viewer.css / viewer.mjs / images / cmaps ...
├── assets/                    # app.ico / app.png 窗口图标
├── requirements.txt           # 运行时依赖
├── requirements-dev.txt       # 开发依赖
└── pyproject.toml             # ruff / mypy 配置
```

运行时依赖（`requirements.txt`）：

```
PySide6>=6.5.0
pypdf>=4.0.0
```

开发依赖（`requirements-dev.txt`）：`ruff`、`mypy`、`Pillow`、`pytest`。

## 五、分层职责（强制边界）

| 层 | 模块 | 只做 | 绝不做 |
|---|---|---|---|
| 编排/入口 | `main.py` | QApplication/QMainWindow 生命周期、文档状态、桥装配、后台任务、关闭清理 | 拼 PDF 逻辑、直接操作 PDF 字节 |
| 展示 | `layout/*` | Qt 控件、布局、对话框、菜单/工具栏/状态栏/标签页 | 调 PDF 服务、碰文件系统、持有业务状态 |
| WebView 服务 | `scheme_handler.py` | 自定义 scheme 静态服务、路径逃逸校验 | 业务规则、渲染逻辑 |
| IPC 桥 | `web_bridge.py` | 暴露 Slot、接收前端消息、委托给编排层 | 直接写盘、持有业务状态 |
| 文档操作 | `pdf_service.py` | pypdf 读取/解密/合并/拆分/提取/旋转/原子写 | 碰 UI、碰 QWebEngine、访问网络 |
| 文件与路径 | `file_manager.py` | 路径规范化与白名单、临时区、预览副本、退出清理 | 业务规则、渲染 |
| 预览前端 | `static/` | 渲染、搜索、大纲、注释编辑 | 写源文件、依赖外网 |

`layout` 通过回调/信号与 `main.py` 解耦；`layout/*` 内不出现任何 `pdf_service` / `file_manager` 导入。

## 六、模块接口要点

### 6.1 `pdf_service.py`

统一业务异常（`PdfToolError` 子类）：`PdfPasswordRequiredError`、`PdfPasswordIncorrectError`、`PdfCorruptedError`、`PdfUnsupportedError`、`PdfRangeError`。所有函数接受/返回 `str`、`Path`、`dict`、`list`，不向调用方暴露 pypdf 对象。

```python
is_encrypted(path)                                  -> bool
open_document(path, password=None)                  -> dict      # 页数/加密/元数据/大纲
decrypt_to_file(source, dest, password=None)        -> str       # 解密到临时文件
merge(inputs, dest)                                 -> str
split(src, ranges, out_dir, password=None)          -> list[str] # ranges 为 "1-3"/"5"/"8-" 字符串
extract(src, pages, dest)                           -> str
rotate(src, page_nums, degree, dest)                -> str
parse_page_range(spec, page_count)                  -> list[int] # 纯逻辑，可单测
write_bytes(dest, data)                             -> str       # 原子写已序列化字节
```

### 6.2 `file_manager.py`

```python
PathValidationError                                  # 路径越界统一异常
is_allowed_path(path, allowed_roots) / assert_allowed_path(...)
is_pdf_file(path) / to_file_url(path)
default_allowed_roots(extra=())                       # 默认根 + 额外允许目录
create_unique_name(target, suffix)                    # 不覆盖的自动编号

TempWorkspace(prefix="pdf-tool-")                     # 进程工作区
  ├ create_temp_copy(source) / is_temp_path(path)
  ├ clear() / cleanup_previous_sessions()

PreviewStore(root, site_root=None)                   # 交给 WebView 的预览副本
  ├ reset() / create_copy(source) / remove_copy(path)
  └ relative_url(path)                                # 相对站点根的 URL，供 ?file=
```

`PreviewStore.site_root` 必须指向自定义 scheme 的站点根（`static/`），否则 `relative_url` 会丢掉 `pdfjs/` 层级导致 404。

### 6.3 `main.py` 关键成员

```python
DesktopPdfApp(QApplication)        # 或独立 MainWindow
MainWindow(QMainWindow)
  ├ start()                       # 装配菜单/工具栏/状态栏/QTabWidget → 清理残留 → 首个标签
  ├ open_file / merge_files / split_file / extract_pages / rotate_pages / save_as
  ├ close_tab / close_current_tab / close_all_tabs
  ├ _on_ipc(...)                  # 由 WebBridge Slot 调用，统一分发
  ├ _start_job(work, on_done, label)   # 唯一后台任务入口（QThreadPool / QRunnable）
  └ _on_close()                   # 释放 WebEngineView → 清临时区 → 重置预览 → 退出
```

### 6.4 `web_bridge.py`（QWebChannel 桥）

```python
class WebBridge(QObject):
    @Slot(int)  notifyDocLoaded(pageCount)
    @Slot(int)  notifyPageChanged(page)
    @Slot()     requestPassword()
    @Slot(str, str) saveResult(requestId, base64)
    @Slot(str, str) saveFailed(requestId, reason)
```

### 6.5 `window.DesktopPdf`（前端桥，与旧契约保持一致）

Python 侧唯一调用的前端面：

```js
save(requestId)                 // 触发 saveDocument，结果经 QWebChannel 回传
addStamp(base64)                // 注入图像到 editorStampAddImage
toggleEditorMode(mode)          // 切换编辑模式（再次调用即退出）
undo() / redo()                 // 预留，当前工具栏未接入
print()                         // 调 PDFViewerApplication.print()
findNext(query, forward, again) // eventBus 派发 find 事件
closeSearch()                   // 关闭查找栏
modes: { NONE, FREETEXT, HIGHLIGHT, STAMP, INK }
```

编辑模式常量（来自 `app_viewer.mjs`）：`NONE=0`、`FREETEXT=1`、`HIGHLIGHT=9`、`STAMP=13`、`INK=15`。

## 七、JS ↔ Python 通信协议

前端经 `QWebChannel` 取得桥对象，调用其 Slot → Python `WebBridge`。消息语义与原协议对齐：

| 名称 | 方向 | 载荷 |
|---|---|---|
| `notifyDocLoaded` / `doc-loaded` | JS→Py | `pageCount` |
| `notifyPageChanged` / `page-changed` | JS→Py | `page` |
| `requestPassword` / `password-request` | JS→Py | 无（触发密码对话框） |
| `saveResult` / `save-result` | JS→Py | `requestId`, `base64` |
| `saveFailed` / `save-failed` | JS→Py | `requestId`, `reason` |

Python → JS 一律通过 `page().runJavaScript(...)` 触发 `window.DesktopPdf?.` 方法；所有调用对 `window.DesktopPdf?.` 做可选链保护。

## 八、线程与 UI 模型（本项目最易出事故处）

1. **所有 PDF IO 与重组在后台线程**：唯一入口 `_start_job()`，使用 `QThreadPool` + `QRunnable`（或单 `QThread`），同一时刻只允许一个任务；结果通过**信号槽**回到主线程（Qt 信号跨线程自动以 `QueuedConnection` 投递，天然线程安全）。
2. **后台线程绝不触碰 Qt 控件 / QWebEngineView**：一切 UI 更新只能通过信号回到主线程执行。
3. **QWebEngineView 必须在主线程创建与增删**：`QTabWidget.addTab` 与 `runJavaScript` 一律主线程；禁止在后台线程 new 任何 QWidget。
4. **WebEngine 初始化不需 Tk 式延迟 pack**：与 tkwry 不同，QtWebEngine 无「同步 pack 重入构造崩溃」问题；但仍须在 `QApplication` 启动后、自定义 scheme 注册完成后创建。
5. **任务取消**：用可取消标志（如 `threading.Event` 或 `QRunnable` 内的 atomic 标志），配合关闭流程，不强杀线程。
6. **关闭清理**：`_on_close` 置 `_shutting_down` → 停止后台任务 → `QWebEngineView` 释放 → 清 `TempWorkspace` → `PreviewStore.reset()` → `QApplication.quit()`；启动时清理上次残留。

## 九、安全约束（不可放宽）

1. **路径白名单**：所有给 WebView 的地址先 `Path.resolve()` 再比对允许根（预览区、用户已选文件、工作区、默认根）。`PreviewStore.relative_url` 与 `scheme_handler` 内部再校验一次。
2. **scheme 处理器路径逃逸校验**：`QWebEngineUrlSchemeHandler` 收到的路径必须规范化后仍位于 `static/` 根，越界一律拒绝（返回空/404）。
3. **不覆盖源文件**：预览、解密一律写副本；保存默认询问是否覆盖，且覆盖走 `write_bytes` 原子替换。
4. **原生 PDF 只读**：PDF.js 预览不写回源文件；保存路径唯一来自 Python 侧。
5. **离线**：静态资源全本地，运行时无任何外网请求（禁用 CDN/外链）。
6. **密钥不落盘**：解密临时文件在会话结束删除，密码不写日志。
7. **WebEngine 安全**：禁关闭 WebEngine 安全能力（如放宽 CSP、关闭同源策略）；仅允许访问自定义 scheme 与必要本地资源。

## 十、质量门禁

配置在 `pyproject.toml`（`line-length=100`、`target-version=py310`、ruff 规则 `E/F/W/I/UP/B/C4`、mypy `python_version=3.10` + `ignore_missing_imports`，files 含 `main.py`/`pdf_service.py`/`file_manager.py`/`scheme_handler.py`/`web_bridge.py`/`layout`）。改完 `.py` 必须全绿：

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy
```

## 十一、风险与应对

| 风险 | 应对 |
|---|---|
| QtWebEngine 体积大、打包复杂 | 打包单独评估（PyInstaller hooks）；开发环境直接走 PySide6 安装包 |
| QtWebEngine 平台/GPU 差异 | 必要时设置 `QTWEBENGINE_CHROMIUM_FLAGS`（如软件渲染 `--disable-gpu`）兜底 |
| 大 PDF 合并耗时 | 后台单任务 + 状态提示；预留取消标志 |
| 保存丢加密/签名 | 保存前弹窗明示「重新生成，加密与数字签名不保留」 |
| 原生按钮删除即坏编辑 | 保留 DOM id，只改样式 |
| 自定义 scheme 路径逃逸 | 强制规范化 + 根校验 |
| QWebChannel 加载失败 | `qwebchannel.js` 随包本地提供；加载失败记日志并降级（只读预览） |
| 图标缺失 | 自动回退文字按钮 |

## 十二、V1 范围

**在 V1**：打开、预览、多标签、合并、拆分、提取页面、旋转、另存；加密文档密码输入；大纲、搜索、文字选择；高亮 / 自由文本 / 绘图 / 插入图像；打印；保存（覆盖或另存）。

**不在 V1**：页面拖拽排序、批量任务队列（V2）、水印 / 元数据编辑 / 版本转换（V3）、批注导出（V4，pypdf 能力有限需单独评估）。