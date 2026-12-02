# 架构说明

## 一句话

界面（小、零依赖）与引擎（大、按需）彻底分开：GUI 只负责文件列表、参数、进度和结果，
真正的转换发生在“用户机器上的 marker 环境”里的一个子进程，模型在需要时才下载。

## 进程模型

```
┌────────────────────────┐         ┌──────────────────────────────┐
│ PDF2MD.exe (GUI)       │         │ marker 环境 python.exe        │
│  tkinter + 标准库      │         │  worker/marker_worker.py      │
│  ├ engine.discover     │  spawn  │  ├ 检查/下载模型              │
│  ├ ConversionJob.run ──┼────────▶│  ├ PdfConverter(配置/渲染器)  │
│  └ 队列 → 界面          │         │  ├ 处理器逐个报进度           │
│                        │◀────────┼─  stdout: JSON 行事件         │
└────────────────────────┘         │  stderr: 人类日志（tqdm 代理） │
                                   └──────────────────────────────┘
```

为什么隔离进程：

* GUI 启动不加载 torch/onnx，秒开；
* 转换崩了只死子进程，界面还在，能看日志；
* 取消 = `terminate()` / `kill()`，不用写协作式取消；
* 引擎可以是任意版本/任意 Python，只要求 `import marker` 能成功。

## worker 协议（stdout，一行一个 JSON）

| event | 字段 | 含义 |
| --- | --- | --- |
| `status` | `message` | 当前阶段文案（加载模型、解析页面…） |
| `progress` | `desc`, `n`, `total` | 进度；`total=100` 时表示百分比（下载） |
| `log` | `line` | 结构化日志 |
| `done` | `outputs[]`, `page_count`, `elapsed` | 成功，给出产物路径 |
| `error` | `message` | 失败原因（界面直接显示） |

stderr 只放人看的东西；worker 用 `StderrProxy` 把 tqdm 进度条（marker 的版面/识别阶段、
Hugging Face 的模型下载）解析成 `progress` 事件，其余字节原样转到真 stderr。

进度去重：同一 `desc` 的 `(n,total)` 或百分比没变就不发，避免刷屏。

## 引擎自举（`pdf2md/bootstrap.py`）

目标机器上**可能什么都没有**：没有 Python、没有 pip、没有 uv、没有 marker。
所以第一次使用是一条完整的自举链，全部装进程序自己的数据目录，不动系统环境：

```
GUI / CLI --install-engine
        │
        ├─ 1. 找 uv：环境变量 PDF2MD_UV → PATH → data\bin → ~\.local\bin → ~/.cargo/bin
        │     都没有 → 下载（16 MB）
        │       来源1  PyPI wheel（官方 → 清华 → 阿里镜像），取 data/scripts/uv.exe
        │       来源2  GitHub release latest 的 uv-x86_64-pc-windows-msvc.zip
        │       下完解压后跑 `uv --version` 自检，失败就换下一个来源
        │
        ├─ 2. 找 Python：`uv python find` 依次试 3.12 / 3.11 / 3.13 / 3.10
        │     一个都没有 → `uv python install 3.12`（python-build-standalone，约 30 MB）
        │
        ├─ 3. `uv venv <data>\engine --python <那个解释器>`（独立环境，不碰系统 Python）
        │
        └─ 4. `uv pip install marker-pdf`，PyPI 官方失败 → 清华 → 阿里
              装完 `importlib.metadata.version('marker-pdf')` 验证
```

进度怎么回传：每一步产生的 uv 输出按行喂给日志；直接下载（uv 本体）用
`on_progress(stage, pct, total)` 报百分比，界面上就是进度条。

## 引擎发现（只是提速，不是前提）

有现成环境就不用再装，`pdf2md.engine.discover_engine(preferred)` 按顺序找：

1. 环境变量 `PDF2MD_ENGINE_PYTHON`
2. 界面里指定的路径（存在设置里）
3. `%LOCALAPPDATA%\PDF2MD\engine`（自举装的）
4. `%USERPROFILE%\marker-env`（如果用户本来就有）
5. 当前解释器、PATH 里的 `python` / `python3`

每个候选都用 `python -c "importlib.metadata.version('marker-pdf')"` 探测，
带 60 秒超时和 (路径, mtime) 缓存。都找不到 → 界面提示“现在准备引擎吗”，
走上面的自举链。

## 模型

| 模式 | 需要的模型 | 加载方式 |
| --- | --- | --- |
| `no_ocr` | 无（只读 PDF 文字层） | — |
| `fast` / `indra` | `datalab-to/indra-ocr`（约 110 MB，ONNX） | `indra_ocr.models.model_dir()` 触发下载 |
| `balanced` / `vllm` | `datalab-to/surya-ocr-2.5`（GGUF，2–3 GB）+ llama-server | surya 推理后端按需启动 |

worker 在转换前调用一次 `model_dir()`：已缓存就秒回（`local_files_only`），
没缓存才联网，下载进度靠 HF 的 tqdm 自动上报。

## 安装包为什么只有 8.9 MB

* PyInstaller onedir 只带 Python 运行时 + tkinter ≈ 31 MB 解压后；
* NSIS `LZMA /SOLID` 压到 8.9 MB；
* 不带 marker、surya、onnxruntime、模型、中文输入法/字体等其他东西；
* HTML 预览自带渲染器，不引第三方 markdown 库。

## 关键取舍

| 取舍 | 选择 | 理由 |
| --- | --- | --- |
| onedir vs onefile | onedir + NSIS | onefile 每次启动解压到 `%TEMP%`，受限环境直接报 `Could not create temporary directory!` |
| GUI 工具包 | tkinter | 零依赖，PyInstaller 体积最小；代价是外观朴素 |
| Markdown 渲染 | 自研子集 | 少一个依赖、少几 MB，marker 输出用到的语法就那些 |
| 引擎安装位置 | 数据目录（非 Program Files） | 不需要管理员权限，卸载不误删用户模型 |
| 模型缓存位置 | Hugging Face 默认缓存 | 多工具共享，不重复下载 |

## 失败模式与表现

| 现象 | 原因 | 界面表现 |
| --- | --- | --- |
| 右上角“未找到 marker 引擎” | 没装/路径不对 | 引导打开“引擎设置”自动安装 |
| 转换失败 + `ModelError` | 首次下载模型失败（断网） | 日志里给出仓库名和网络提示 |
| 失败 + `llama-server binary not found` | 均衡模式缺 llama-server | 提示改用“快速/无 OCR” |
| 取消后“已取消” | 进程被杀 | 输出目录可能残留半成品，可手动删 |
