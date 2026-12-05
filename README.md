# PDF2MD —— 小前端 + marker 引擎 + 模型按需下载

把 PDF 转成 Markdown / HTML 的 Windows 桌面小工具。界面很轻（tkinter，零第三方依赖），
干活的是 [marker-pdf](https://github.com/datalab-to/marker)。

**不假设目标机器上有什么**：不需要预装 Python、pip、uv 或 marker。第一次用时程序自己
下载 uv（约 16 MB）→ 按需装 Python 3.12（约 30 MB）→ 在数据目录里建独立环境装
marker-pdf（约 500 MB）。模型等第一次转换时才下载。

**安装包只有 9.0 MB** —— 因为里面根本没有引擎和模型，只有界面。

> ⚠️ **首次使用要联网，大约 600 MB**：uv 16 MB + Python 3.12 30 MB（本机已有就不下）
> + marker-pdf 及其依赖约 500 MB。装完第一次转换再下识别模型（快速模式约 110 MB）。
> 装的时候有进度条和日志；**中途关掉不要紧，下次进来点“继续准备”会接着装**。

| 东西 | 在哪 | 多大 |
| --- | --- | --- |
| GUI 安装包 | `dist/PDF2MD-Setup-2.1.4.exe` | **9.0 MB** |
| 便携包 | `dist/PDF2MD-2.1.4-portable.zip` | 12.2 MB |
| 安装后占盘 | `%LOCALAPPDATA%\Programs\PDF2MD` | 35 MB |
| uv（自下载） | `%LOCALAPPDATA%\PDF2MD\bin\uv.exe` | 16 MB |
| llama-server（均衡/精准，一键装） | `%LOCALAPPDATA%\PDF2MD\bin` | 下载 24 MB / 解压约 60 MB |
| Surya GGUF 模型（一键装） | `%LOCALAPPDATA%\PDF2MD\models` | 1.13 GB + 198 MB |
| Python 3.12（本机没有才装） | uv 的 python 目录 | 30 MB |
| marker 环境 | `%LOCALAPPDATA%\PDF2MD\engine` | 约 0.5 GB |
| 识别模型（快速模式） | `~/.cache/huggingface` | 约 110 MB（首次转换下载） |
| 识别模型（均衡/精准） | `%LOCALAPPDATA%\PDF2MD\models` | 约 1.4 GB（一键装） |

## 为什么能这么小

1. **前端零依赖**：tkinter + 标准库。HTML 预览是自带的 Markdown 渲染器（`pdf2md/md2html.py`），
   不引 markdown-it / pygments 之类。
2. **引擎自举，不靠用户预装**：`pdf2md/bootstrap.py` 按顺序准备
   uv（有就用，没有从 PyPI wheel / 国内镜像 / GitHub 下）→ Python
   （找到系统的 3.10–3.13 就用，一个都没有就让 uv 装 3.12）→ `uv venv` 独立环境
   → `uv pip install marker-pdf`（官方源失败自动换清华/阿里镜像）。
   `engine.py` 仍会优先复用机器上已有的 marker（比如 `~\marker-env`），但那只是提速，不是前提。
3. **模型按需下载**：转换前 worker 只做一次模型检查，缺什么交给 marker/Indra 自己从
   Hugging Face 拉，进度通过 stderr 代理解析成界面进度条（“下载模型 45%”）。
4. **转换跑在独立进程里**：GUI 进程不加载 torch/onnx，启动快、崩了也不连累界面，
   取消就是杀进程。

## 目录结构

```
pdf2md-app/
├─ pdf2md/                GUI 与打包层（零第三方依赖）
│  ├─ gui.py              tkinter 界面：拖放、批量、进度、日志、引擎设置
│  ├─ engine.py           引擎发现/安装 + 转换子进程
│  ├─ llama.py            llama-server 一键下载/解压/试跑（均衡模式用）
│  ├─ md2html.py          零依赖 Markdown → HTML（目录、表格、公式、图片内嵌）
│  ├─ settings.py         设置与数据目录（支持便携模式）
│  ├─ text.py             页码范围、体积/耗时格式化
│  └─ __main__.py         CLI：GUI / --engine-check / --install-llama / --convert
├─ worker/
│  └─ marker_worker.py    在 marker 环境里跑的转换器（JSON 行协议）
├─ packaging/             launcher.py、图标、版本信息、快速上手
├─ installer/pdf2md.nsi   NSIS 安装包脚本
├─ scripts/               build.py（打包）、make_icon.py（生成图标）
├─ tests/                 pytest：142 个用例
└─ docs/                  ARCHITECTURE.md、VERIFY.md
```

## 用起来

**界面**：拖 PDF 进窗口 → 选输出格式/模式 → 开始转换。每个 PDF 一个文件夹：
`<名字>.md`、`<名字>.html`、`<名字>_meta.json` 和提取出来的图片。

第一次点“开始转换”时如果还没有引擎，程序会问要不要现在准备（一次约 600 MB），
点“是”后弹窗里能看到 uv / Python / marker-pdf 每一步的进度。

“引擎设置”里还能：

* **换引擎目录**（磁盘不在 C 盘、或者系统盘快满时用）。目录不可写会给明确提示。
* **继续准备**：检测到上次装到一半，按钮会变成“继续准备引擎”，已下好的部分不重来。
* **清空重建**：复用旧引擎前会真的 `import marker` 冒烟；发现 1.x 旧版或导入失败，会提示重建。
* **一键装均衡模式**（llama-server + 模型）：点“⬇ 一键安装（llama-server + 模型，约 1.4 GB）”，
  程序自己：查 llama.cpp 最新 release → 下载 Windows CPU 包（24 MB）→ 解压 → 试跑
  `llama-server --version`；再下 Surya 的 GGUF（模型 1.13 GB + mmproj 198 MB，支持断点续传，
  Hugging Face 连不上自动换 hf-mirror）。装到 `%LOCALAPPDATA%\PDF2MD\bin` 和 `models`，
  装完自动配好，转换时不用再联网下模型。也可以手动填路径或用环境变量。
  没配时选“均衡/精准”会直接弹提示并退回原模式。
* **打开日志**：安装/转换的每一步（含耗时、用了哪个下载源）都写在
  `%LOCALAPPDATA%\PDF2MD\logs\` 里，反馈问题时直接发这个文件。

**命令行**（同一个 exe，无需界面）：

```bat
PDF2MD.exe --install-engine          :: 准备引擎（断点续装；失败会清理半成品）
PDF2MD.exe --install-engine --rebuild :: 清空引擎目录后重装
PDF2MD.exe --engine-check            :: 看看引擎和 llama-server 在哪
PDF2MD.exe --llama-check             :: 只看 llama-server（均衡/精准模式用）
PDF2MD.exe --install-llama           :: 一键装 llama-server + Surya 模型（约 1.4 GB）
PDF2MD.exe --bootstrap-debug         :: 自举诊断（uv/Python 查找、目录可写性）
PDF2MD.exe --convert "D:\a.pdf" "D:\b.pdf" --out D:\out --mode fast --pages 1-5
```

**便携模式**：exe 旁边放个空文件 `pdf2md.portable`，设置和日志就写到 `data\`。

## 三种转换模式

| 模式 | 引擎 | 适合 | 代价 |
| --- | --- | --- | --- |
| 快速（默认） | Indra ONNX 版面 + 行级 OCR | 绝大多数 PDF，纯 CPU | 首次下载约 110 MB 模型 |
| 无 OCR | 只用 PDF 文字层 | 电子版、追求速度 | 扫描件没有字 |
| 均衡 / 精准 | Surya VLM（llama-server） | 表格、公式、复杂中文排版 | 一键装 llama-server + 约 1.4 GB 模型 |

均衡/精准模式依赖外部 `llama-server`。“引擎设置”里点一下就能自动装好（约 25 MB），
没装时选该模式会直接拦住并提示；“引擎设置”里也可以手动填路径（填目录也行）。
命令行 `--llama-check` 只看这一项，`--install-llama` 直接装。

## 自己构建

```bash
uv venv .venv-build --python 3.12
uv pip install --python .venv-build/Scripts/python.exe pyinstaller pytest
python scripts/make_icon.py                 # 生成 pdf2md.ico
python scripts/build.py                     # onedir exe + NSIS 安装包
python -m pytest -q                         # 142 passed
```

默认打 **onedir**：onefile 每次启动都要把十几 MB 解压到 `%TEMP%`，在受限环境里
（临时目录不可写、杀软盯着）会直接失败（`Could not create temporary directory!`）。
onedir 装进安装目录后启动更快，NSIS 用 LZMA 压一下体积和单文件差不多。
仍然需要单文件时：`python scripts/build.py --exe --onefile`。

## 卸载

卸载程序会问要不要删 `%LOCALAPPDATA%\PDF2MD`（设置、日志、约 600 MB 的引擎）。
标记为“静默卸载”时一律保留数据。模型缓存在 `~\.cache`，卸载不动它——
你重装后能直接接着用，不用重新下 110 MB。

## 已知限制

* 均衡/精准模式的 llama-server 和模型都没打进安装包，但可以一键装（约 1.4 GB，
  多源+断点续传）；不装也能一直用快速模式。
* HTML 里的公式用 MathJax CDN 渲染，离线时降级显示 TeX 原文。
* 界面是中文，只测过 Windows 10/11 x64。
* 拖放用 Win32 `WM_DROPFILES`，失败会自动禁用，不影响“添加 PDF”按钮。

## 验证

见 [docs/VERIFY.md](docs/VERIFY.md)：真机跑过的命令、真实转换耗时、打包体积。
设计和协议细节见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

MIT License。
