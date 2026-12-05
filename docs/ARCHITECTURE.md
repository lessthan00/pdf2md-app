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

### 失败、续装、清理

| 机制 | 做法 |
| --- | --- |
| 断点 | 引擎目录里的 `.bootstrap-state.json` 记 `stage`（uv/python/venv/pip/done）和时间戳；重进时界面读它，按钮变“继续准备”。venv 已可用就不重建，`uv pip install` 本身是增量的，所以续装等于“接着跑”，已下载的包不会重下。 |
| 换源判定 | 只看**网络类**错误（DNS/超时/连接/SSL/代理/5xx）才换下一个 PyPI 镜像。磁盘满、权限错、包冲突这类直接带原始 stderr 中止——换源只会浪费十分钟再报一个误导性的错。 |
| 磁盘 | 开始前查剩余空间（`shutil.disk_usage`），不到 1.2 GB 直接提示，不会装到一半 ENOSPC；pip 阶段真遇到 ENOSPC 也会识别并清理。 |
| 清理 | 任何一步失败都 `rmtree` 引擎目录并写 `stage=error`，下次不会在“看起来有 marker 但缺文件”的脏环境里重试。 |
| 版本 | pip 之后校验 `importlib.metadata.version('marker-pdf') ≥ 2.0`；镜像同步慢装到 1.x 会继续换源。 |
| 复用旧引擎 | 发现已有环境时默认用 `probe_marker`（查元数据）；界面再补一次 `smoke_engine`（真 `import marker`），失败或 1.x 就提示重建。 |

### 下载的东西先当可疑文件

uv.exe 下载完要过三关：大小 ≥ 1 MB、文件头是 `MZ`（PE）、能跑 `uv --version`。
任何一关不过就删掉换下一个来源，**最多试 3 个来源**（按 `MAX_UV_SOURCES`）。

### 日志

`runlog.py` 在程序启动时把日志写到 `%LOCALAPPDATA%\PDF2MD\logs\pdf2md-<时间>.log`，
每行带时间戳和相对耗时；bootstrap、引擎对话、转换 worker 的输出都走同一份。
界面“日志”按钮直接打开目录。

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

## llama-server 发现（只服务均衡/精准模式）

快速/无 OCR 完全不碰它；均衡/精准走 Surya VLM，surya 自己在 import 时读
`LLAMA_CPP_BINARY`（`surya/settings.py`），必须是可执行文件路径。

`pdf2md.engine.find_llama_server(configured)` 的顺序：

1. 界面“引擎设置”里填的路径（填目录也行，会自动找 `llama-server.exe`）
2. 环境变量 `PDF2MD_LLAMA_SERVER`
3. 环境变量 `LLAMA_CPP_BINARY`（surya 原生的名字）
4. `PATH` 里的 `llama-server` / `llama-server.exe`
5. 数据目录 `bin`、`~/llama.cpp/build/bin`、`~/llama.cpp`、`~/.cache/llama.cpp`

找到之后：GUI 在起 worker 时把它写进子进程环境 `LLAMA_CPP_BINARY`（`engine_env()`），
worker 也自己再查一遍（直接跑 worker 时可用）；`--llama-check` 打印同一个结果。

**后端必须钉住**：surya 不指定后端时按“有 NVIDIA 显卡 → `vllm`（用 docker/podman
起容器）”选。没装/没启动 Podman 就会 `Surya inference server unavailable (podman run
failed…)`，然后 marker 降级成 Indra 全页 OCR——用户以为均衡模式在跑，其实没跑。
所以找到 llama-server 时 `engine_env()` 会 `setdefault(SURYA_INFERENCE_BACKEND,
"llamacpp")`（用户显式设了 vllm 等就保留），worker 里也做同样处理。

没找到时有两层提示：选“均衡/精准”模式时弹窗并退回原模式；转换日志里再写一次
“需要 llama-server，失败就改用快速/无 OCR”。装了外部推理服务的话，设
`SURYA_INFERENCE_URL` 可以不装 llama-server（worker 会跳过二进制检查）。

### 一键安装（`pdf2md/llama.py`）

用户不该自己去 GitHub 找 zip。界面上的“⬇ 一键安装 llama-server”和
`--install-llama` 走同一条链：

```
GitHub API 查 release（llama.cpp 的二进制在 nightly prerelease 里，
        latest 那个 v1.1.0 没有资产）
  → 取第一个 llama-*-bin-win-cpu-x64.zip（不挑显卡，哪台机器都能跑）
  → 下载（镜像前缀回退：官方 → ghfast.top → gh-proxy.com，
          哪个来源查到的 API 就优先用哪个下；90 秒内不到 1/4 判“太慢”换源，
          读超时 30 秒，整次下载 300 秒硬超时）
  → 解压到 <数据目录>/llama-staging-<pid>，只取 .exe/.dll
        （zip 是扁平结构，llama-server.exe 只是个壳，必须连同目录的
         llama-*-impl.dll / ggml*.dll / mtmd.dll 一起解）
  → 试跑 llama-server --version（本机 0.3 秒，stderr 里带 version:）
  → 成功：移到 data/bin，写 .llama-version；失败：清掉 staging 换下一个来源
```

几个坑都在代码里处理了：

* **DNS/握手卡死**不受 socket timeout 管，所以每次网络调用再套一层线程 join 硬超时；
* **断流**（`IncompleteRead`）很常见，按“这个来源不行”换下一个；
* **CCF/受控文件夹**下 `tempfile.mkdtemp` 的 0o700 会建出自己都写不进的目录，
  staging 改成普通 `mkdir`；
* 下载到的 exe 必须真的能跑（`--version` 成功）才落盘，避免把被网关替换的
  文件当成功。

模型也一起下（同一按钮）：

```
surya-2.5.gguf（1.13 GB）+ surya-2.5-mmproj.gguf（198 MB）
  → 先探 huggingface.co / hf-mirror.com 哪个通，再按顺序回落下
  → .part 文件 + Range 断点续传（1.1 GB 重下太亏）
  → 120 秒内不到剩余量的 2% 判“太慢”，换下一个源
  → 校验 GGUF 头（前 4 字节）和最小体积，放 data/models
```

转换时 `engine_env()` 把 `SURYA_GGUF_LOCAL_MODEL_PATH` /
`SURYA_GGUF_LOCAL_MMPROJ_PATH` 指过去，surya 直接用本地文件，不再连 Hugging Face。

**Windows 上服务由 worker 自己起**：surya 0.24 的 `inference/backends/spawn.py` 用
`os.waitpid` / `os.WNOHANG` 判断服务存活——Windows 上 `os.WNOHANG` 不存在，会
`AttributeError` 然后 marker 降级成 Indra（2.1.4 之前的崩溃就是这样）。所以 worker 在
Windows 上按同样参数自己起 `llama-server`（`--alias datalab-to/surya-ocr-2.5 --jinja
--special`，ctx 16384 / parallel 2，可用 `SURYA_INFERENCE_CTX_SIZE` /
`SURYA_INFERENCE_PARALLEL` 覆盖），等 `/health` 200 后设 `SURYA_INFERENCE_URL`，
让 surya 走“外部服务”分支（不 spawn）；转换结束 terminate。

装完路径直接写进设置；`find_llama_server` 本来就会找 `data/bin`，所以下次启动
不用再配。

## 模型

| 模式 | 需要的模型 | 加载方式 |
| --- | --- | --- |
| `no_ocr` | 无（只读 PDF 文字层） | — |
| `fast` / `indra` | `datalab-to/indra-ocr`（约 110 MB，ONNX） | `indra_ocr.models.model_dir()` 触发下载 |
| `balanced` / `vllm` | `datalab-to/surya-ocr-2.5-gguf`（surya-2.5.gguf 1.13 GB + mmproj 198 MB）+ llama-server | 一键装好；surya 通过 `SURYA_GGUF_LOCAL_*` 直接用本地文件 |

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
| 后台任务回界面 | 队列 + 主线程轮询（`EngineDialog._poll`） | tkinter 非线程安全，工作线程里调 `after()` 会偶发 `main thread is not in main loop` |

## 失败模式与表现

| 现象 | 原因 | 界面表现 |
| --- | --- | --- |
| 右上角“未找到 marker 引擎” | 没装/路径不对 | 引导打开“引擎设置”自动安装 |
| 转换失败 + `ModelError` | 首次下载模型失败（断网） | 日志里给出仓库名和网络提示 |
| 失败 + `llama-server binary not found` | 均衡模式缺 llama-server | 选模式时就拦住并提示；日志里给出路径填法 |
| llama-server 下载断流/太慢 | 公司网络拦 GitHub | 自动换镜像；仍失败则日志说明原因，快速模式不受影响 |
| 模型下载被墙/断流 | Hugging Face 在国内不稳定 | 自动换 hf-mirror；.part 续传；仍失败日志说明 |
| 取消后“已取消” | 进程被杀 | 输出目录可能残留半成品，可手动删 |
