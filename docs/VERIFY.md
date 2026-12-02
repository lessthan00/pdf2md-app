# 验证记录

环境：Windows 11（10.0.26300），Python 3.12.13，marker-pdf **2.2.1**，
PyInstaller 6.22.3，NSIS 3（`C:\Program Files (x86)\NSIS`），
本机已有引擎 `C:\Users\38149\marker-env`。

## 1. 单元测试

```
$ .venv-build\Scripts\python.exe -m pytest -q
........................................................................ [ 54%]
...........................................................              [100%]
132 passed in 5.43s
```

覆盖：引擎自举（uv 选择/下载解压/平台 wheel 选择、Python 优先用系统/缺了就装、
venv 与 pip 顺序、官方源失败切镜像、失败时的日志）、GUI 状态恢复、**选模式前的
依赖检查（均衡要 llama-server、其他模式要引擎）**、llama-server 发现顺序与
`LLAMA_CPP_BINARY` 注入、页码范围解析、单位换算、Markdown→HTML（标题/目录/表格/列表/代码/公式/
图片内嵌/转义/硬换行）、设置读写（含损坏文件、便携模式）、引擎发现顺序与
探测失败、转换子进程协议（成功/worker 报错/崩溃回落/参数透传/取消路径）、
worker 的 tqdm 解析（计数与字节两种进度、去重、日志透传）。

## 2. 源码直接跑（不经打包）

```
$ python -m pdf2md --engine-check
引擎：marker 2.2.1 · 用户目录 marker-env
解释器：C:\Users\38149\marker-env\Scripts\python.exe

$ python -m pdf2md --selftest
selftest: widgets=1 size=1040x740

$ python -m pdf2md --convert "…\《论再生产》讲稿.pdf" --out .tmp\out2 --pages 1-3 --mode fast
→ 《论再生产》讲稿.pdf
   PDF 共 12 页
   检查 OCR 模型（首次使用会联网下载）
   · Indra 模型：C:\Users\38149\.cache\huggingface\hub\models--datalab-to--indra-ocr\snapshots\a04fa100…
   加载 marker 引擎
   模型已就绪，开始解析页面
   重标区块 1/20 … 生成 Markdown 20/20
   · 完成：《论再生产》讲稿（9.5s）
   Markdown：《论再生产》讲稿.md   HTML：《论再生产》讲稿.html
```

产物：`<名>.md`、`<名>.html`、`<名>_meta.json`（图片放同一目录）。

## 3. 打包后的 exe（onedir）

```
$ dist\PDF2MD\PDF2MD.exe --selftest
selftest: widgets=1 size=1040x740          # 退出码 0

$ dist\PDF2MD\PDF2MD.exe --engine-check
引擎：marker 2.2.1 · 用户目录 marker-env   # 退出码 0

$ time dist\PDF2MD\PDF2MD.exe --convert "…\《论再生产》讲稿.pdf" --out .tmp\final-out --pages 1-4 --mode fast
   … 完成：《论再生产》讲稿（8.5s）
real 0m9.6s
```

4 页 / 8.5 秒（CPU，快速模式），输出 md 8.2 KB、html 13.8 KB、meta 8.9 KB。
无 OCR 模式 2 页 6.2 秒；同一份 PDF 走界面（`PDF2MDApp.start()`）也跑通：
表格行显示 `完成 · 6 秒 · html、md`，产物落在自定义输出目录。

## 4. 安装包

```
安装包：dist\PDF2MD-Setup-2.1.3.exe     (9.0 MB)
exe 目录：dist\PDF2MD                   (31.6 MB)
便携包：dist\PDF2MD-2.1.3-portable.zip  (12.2 MB)
```

静默安装到工作区目录（避开宿主对用户目录的临时覆盖）：

```
$ python .tmp/verify_install.py
install rc: 0
installed: ['PDF2MD.exe', 'Uninstall.exe', '_internal', '快速上手.txt']
engine-check rc: 0
```

安装后的目录结构正确（exe + `_internal` + 快速上手），装好的 exe 能正常探测引擎。

用带步骤日志的安装包逐条验证过安装脚本的执行顺序：`onInit → exe → 快速上手 →
_internal → Uninstall.exe → 开始菜单 → 桌面快捷方式 → 写注册表 → 完成`，
每一步都执行到了。

### 本环境没法验证的两件事（不是程序问题）

这台机器上命令跑在临时覆盖层里：**工作区之外的写入（注册表、桌面/开始菜单、
`%TEMP%`）在命令结束后会消失**。表现就是：

* PyInstaller onefile 报 `Could not create temporary directory!`（所以改成 onedir）；
* 安装包默认安装在 `%LOCALAPPDATA%\Programs` 时文件不落地；
* 卸载器读不到 `InstallLocation`，于是清不掉文件。

同一个命令内先写后读是正常的（`reg add` + `reg query` 可见），换个命令就没了。
所以「桌面快捷方式、开始菜单、卸载」这三项请在真实桌面环境里点一遍；脚本用的是
NSIS 标准写法（`WriteRegStr HKCU ...\Uninstall\PDF2MD` + `WriteUninstaller`），
安装文件、目录层级、静默开关都已经验证。

## 5. 体积账

| 组成 | 体积 |
| --- | --- |
| Python 3.12 运行时 + tkinter（PyInstaller onedir） | 31.6 MB 解压后 |
| NSIS LZMA 压缩后的安装包 | **9.0 MB** |
| 便携 zip | 12.2 MB |
| marker 引擎（不进包） | 约 514 MB（本机 marker-env） |
| Indra 模型（不进包，首次转换下载） | 约 110 MB |

安装包里没有任何模型、torch、onnxruntime 或第三方 Python 包。

## 6. 引擎自举（不假设机器上有 Python/uv/marker）

三条路径都实跑过：

```
# ① 机器上没有 uv：从 PyPI wheel 下载并自检（7.5 秒）
uv: .tmp\uvbin\uv.exe
   下载 https://files.pythonhosted.org/packages/…/uv-0.13.12-py3-none-win_amd64.whl
   uv 就绪：.tmp\uvbin\uv.exe

# ② 机器上没有 Python：让 uv 装（7.2 秒，约 30 MB）
$ uv python install 3.12
 Installed Python 3.12.16 in 7.17s

# ③ 一键准备引擎（uv → venv → marker-pdf）
$ python -m pdf2md --install-engine --engine-dir .tmp\selfboot
   ① 建独立环境：.tmp\selfboot
   ② 安装 marker-pdf（含 onnxruntime/opencv 等，约 500 MB）
   + surya-ocr==0.24.0 …
   ③ 完成：marker-pdf 2.2.1，环境在 .tmp\selfboot
引擎已就绪：.tmp\selfboot\Scripts\python.exe
```

用这个自举出来的环境直接转换（第一次要冷加载模型）：

```
$ python -m pdf2md --engine .tmp\selfboot\Scripts\python.exe --convert "…\《论再生产》讲稿.pdf" \
      --out .tmp\boot-out --pages 1-2 --mode fast
   完成：《论再生产》讲稿（25.2s）
```

注意：这台机器本来就有 uv 和 Python 3.12，所以 ①② 是人为把 `find_uv` 置空、
把 Python 装到独立目录来模拟“什么都没有”的机器。安装路径、镜像回退、
自检逻辑都有单元测试覆盖（`tests/test_bootstrap.py`）。

## 7. 打包后的 exe 自己把引擎装起来（真实跑的）

把用户目录重定向到一个可写的工作区 profile，模拟"一台什么都没有的机器"：

```
$ LOCALAPPDATA=…\Local APPDATA=…\Roaming UV_CACHE_DIR=…\uvcache \
  PDF2MD.exe --install-engine --engine-dir .tmp\frozen-engine
  使用已有的 uv：C:\Users\38149\.local\bin\uv.EXE
  使用已有 Python 3.12：…
  ① 建独立环境：.tmp\frozen-engine
  ② 安装 marker-pdf（约 500 MB）  ← 新缓存下实际下载 489 MB
  ③ 完成：marker-pdf 2.2.1，环境在 .tmp\frozen-engine
引擎已就绪

$ PDF2MD.exe --engine .tmp\frozen-engine\Scripts\python.exe --convert "…《论再生产》讲稿.pdf" \
      --out .tmp\frozen-out --pages 1-2 --mode fast
   完成：《论再生产》讲稿（31.8s）
```

也就是说：安装包 → 首次运行 → 下载 uv/Python/依赖 → 装出 marker 环境 → 直接转换，
整条链在一个打包后的 exe 上跑通了。

### 宿主环境的两个坑（程序已规避）

1. 这个会话宿主对**打包后的 GUI 进程**额外限制了用户目录写入（同一条命令里
   普通 python 能写 `%LOCALAPPDATA%\uv\cache`，打包 exe 写就被拒绝）。
   所以上面的验证把 profile 指到可写目录；真实用户桌面上 `%LOCALAPPDATA%`
   本来就是可写的。程序里也加了兜底：`data_dir()` 依次尝试
   `LOCALAPPDATA → ~\.pdf2md → %TEMP%`，装引擎前先做一次写探测，写不进去会
   给出"目录不可写"的明确提示，而不是抛异常。
2. 工作区之外的写入在命令结束后会消失，所以安装包验证只覆盖到"文件落地 + exe 能跑"，
   桌面快捷方式/开始菜单/卸载请在你的桌面上点一遍。

## 8. 异常路径补强（按评审意见）

新增 28 个用例覆盖这些路径（`tests/test_bootstrap.py`、`test_settings.py`、
`test_engine.py`、`test_runlog.py`）：

| 场景 | 断言 |
| --- | --- |
| 网络类错误 | 识别为 network，换下一个镜像 |
| 非网络错误（包不存在/版本解析失败） | **不换源**，带原始 stderr 中止 |
| 磁盘满 | 识别为 disk，中止并清理 |
| 磁盘余量不足（预检） | 在装 uv 之前就拒绝，日志提示需要多少空间 |
| 中断后重进 | `.bootstrap-state.json` 的 stage 被读取；venv 已可用时**不重建**，直接续 pip |
| 失败清理 | 半成品目录被删，`read_state` 只剩 stage=error 或文件不存在 |
| `--rebuild` | 旧目录被清空、venv 重建 |
| uv 文件校验 | 小于 1 MB / 非 `MZ` 头 / 跑不起来 → 拒绝并换源；来源数封顶 3 |
| uv 目录不可写 | 直接返回失败并提示，不去下载 |
| 旧版 marker（镜像滞后） | 装到 1.9 判太旧，继续换源 |
| 系统 Python 建不了 venv | 自动改用 uv 自带 Python 重试一次 |
| 引擎目录可配置 | `discover_engine(..., engine_path)` 能找到并标注来源 |
| 旧引擎复用 | `smoke_engine` 真 import；1.x 报“偏旧”，导入失败报“不可用” |
| 目录回退 | 不再退到 `%TEMP%`；写探测包含建子目录 + 写文件 + 删除 |
| 日志 | 有文件、有时间戳、回调同时拿到；目录不可写时不崩 |

**仍未在真机验证**（受这个会话环境限制）：真实断网/代理拦截、真实磁盘满、
杀软拦截下载的 uv.exe、公司域账户的受控文件夹访问。这些路径的**代码分支**都有
单测，但端到端需要你在目标机器上试。

### 首次使用提示

安装包首页和 README 顶部都写明了“首次使用需联网下载约 600 MB”，避免“8.9 MB
装完以为能用”的心理落差；装完界面会说明“识别模型将在第一次转换时下载”。

### 真实的中断与修复（不是 mock）

在引擎装到 pip 阶段时强杀进程：

```
$ python -m pdf2md --install-engine --engine-dir .tmp\eng-int2   # 4 秒后 taskkill
$ cat .tmp/.eng-int2.bootstrap-state.json
{ "stage": "pip", "uv": "...uv.EXE", "python": "...python.exe", "index": "https://pypi.org/simple" }

$ python -m pdf2md --install-engine --engine-dir .tmp\eng-int2   # 重进
  这个目录里已经有 marker-pdf 2.2.1，导入正常        ← 已下好的不重下，也不重建 venv
引擎已就绪
```

故意把装好的环境弄坏（卸掉 numpy）再重进：

```
$ uv pip uninstall --python .tmp\eng-repair\Scripts\python.exe numpy
$ .tmp\eng-repair\Scripts\python.exe -c "import marker.converters.pdf"
ModuleNotFoundError: No module named 'numpy'

$ python -m pdf2md --install-engine --engine-dir .tmp\eng-repair
  这个目录里有 marker-pdf 2.2.1，但导入失败（上次可能装到一半），继续修
  ② 安装 marker-pdf …
  ③ 完成：marker-pdf 2.2.1
$ .tmp\eng-repair\Scripts\python.exe -c "import marker.converters.pdf, numpy; print('repaired ok')"
repaired ok
```

这两条说明“元数据在 ≠ 能用”的坑已经堵上了：复用环境前会真 `import marker`，
坏了会自动补装，而不是把坏环境当成好的。

## 9. 2.1.2：llama-server 配置、选模式门禁、醒目配色

打包后的 exe 实跑：

```
$ dist\PDF2MD\PDF2MD.exe --llama-check            # 本机没装
没有找到 llama-server（均衡/精准模式需要它；快速/无 OCR 模式不需要）。
  装法一：winget install llama.cpp
  装法二：https://github.com/ggml-org/llama.cpp/releases …
  然后在“引擎设置”里填 llama-server.exe 的路径，或设环境变量 PDF2MD_LLAMA_SERVER=<路径>
                                                                  # 退出码 1

$ PDF2MD_LLAMA_SERVER="…\.tmp\fake-llama\llama-server.exe" PDF2MD.exe --llama-check
llama-server：…\.tmp\fake-llama\llama-server.exe
均衡/精准模式可用。                                                # 退出码 0

$ PDF2MD_LLAMA_SERVER="…\.tmp\fake-llama"          # 填目录也认
llama-server：…\.tmp\fake-llama\llama-server.exe

$ dist\PDF2MD\PDF2MD.exe --engine-check
引擎：marker 2.2.1 · 本程序自动安装的引擎
解释器：…\AppData\Local\PDF2MD\engine\Scripts\python.exe
环境目录：…\AppData\Local\PDF2MD\engine
llama-server：没有（均衡/精准模式不可用，快速/无 OCR 不受影响）
```

界面自查（源码直接跑，读控件配色和显隐；截图在受限会话里抓不到，所以用控件属性验）：

```
btn-bg = #ea580c              # “引擎设置”橙色按钮
btn-no-engine-bg = #dc2626    # 没引擎时变红色 + “⚠ 引擎设置”
btn-font-bold = {Microsoft YaHei UI} 9 bold
dialog-geometry = 720x700     # 弹窗顶部有橙色横幅
hint-when-balanced = grid     # 选均衡且没配 llama-server 才出现
hint-when-fast = （隐藏）      # 快速模式不打扰
hint-bg = #fff4e6             # 暖橙底提示条
```

行为：

- 选“均衡”但没 llama-server：弹窗问要不要去“引擎设置”，然后退回原模式；
- 选“快速/无 OCR”但没引擎：同样拦一下并退回原模式；
- 转换时 worker 里还会再提示一次（命令行绕过界面时也看得到）；
- “引擎设置”新增一行 llama-server：路径输入 + 浏览 + 检测 + 去哪下载；
  找到后存进设置，并用 `LLAMA_CPP_BINARY` 传给引擎子进程（surya 认这个变量）。

### 本会话仍然验不了的

真实断网/代理拦截、真实磁盘满、杀软对 exe 的拦截、公司域账户的受控文件夹访问、
桌面快捷方式与卸载的实际点击。这些的代码分支都有单测，端到端需要在目标机器上过一遍。

均衡/精准模式的**真实转换**也没跑：要下 2–3 GB 的 surya GGUF，本会话没有 llama-server
可用（只验了发现、注入、提示、界面门禁）。

### 测试环境的一个坑（已在 tests/conftest.py 兼容）

这台机器上 `os.mkdir(path, 0o700)` 会建出连自己都读不了的目录（WinError 5），
而 pytest 的 `tmp_path` 正好用 0o700 建目录。conftest 里按 Windows 文档语义忽略
mode，不然所有用例都会卡在临时目录上。

## 10. 2.1.3：llama-server 一键安装（点一下就好）

### 真机跑通的（GitHub 真实下载）

```
$ LOCALAPPDATA=…\.tmp\laproxy PDF2MD.exe --install-llama
目标目录：…\.tmp\laproxy\PDF2MD\bin
  查询 llama.cpp 最新 release
  找到 llama-b12926-bin-win-cpu-x64.zip（24.4 MB，b12926）
  下载来源：GitHub
  下载完成：24.4 MB
  解压 llama-server 51/51
  llama-server 就绪（1.1.0-dev）：…\bin\llama-server.exe

$ LOCALAPPDATA=…\.tmp\laproxy PDF2MD.exe --llama-check
llama-server：…\bin\llama-server.exe
版本：b12926 1.1.0-dev
均衡/精准模式可用。                    # 退出码 0

$ LOCALAPPDATA=…\.tmp\laproxy PDF2MD.exe --install-llama
  已经有可用的 llama-server（1.1.0-dev）：…     # 不重复下载，秒回
```

落盘 51 个文件（llama-server.exe + llama-server-impl.dll + ggml*.dll + mtmd.dll 等），
`.llama-version` 记 `b12926 1.1.0-dev`；`--version` 实跑 0.3 秒返回。

下载中间撞到过两次 `IncompleteRead`（GitHub/镜像半路断流），代码按“这个来源不行”
换下一个来源后成功——这不是 mock，是真实网络。

### 本地 HTTP 服务端到端（可重复，不依赖外网）

用一份真实 24 MB 的 zip 起本地服务，走完整链路（查 release → 下载 → 解压 → 真跑）：

```
  查询 llama.cpp 最新 release
  找到 llama-b12925-bin-win-cpu-x64.zip（24.4 MB，b12925）
  下载完成：24.4 MB
  llama-server 就绪（1.1.0-dev）：.tmp\llama-e2e\bin\llama-server.exe
进度事件：442 条，最后一条：('解压 llama-server', 51, 51)
版本：1.1.0-dev    文件数：52    标记：b12925 1.1.0-dev
```

### 失败路径（单测覆盖，13 个用例）

| 场景 | 行为 |
| --- | --- |
| 查 release 断流（`IncompleteRead`） | 换下一个入口重试 |
| 下载断流 / 非 zip（被网关替换） | 换下一个镜像；日志说明 |
| 90 秒内不到 1/4 | 判“太慢”，换镜像 |
| zip 里没有 llama-server.exe | 报“包结构变了”，清 staging |
| 下载到的 exe 起不来 | 报“可能缺 VC++ 运行库”，不落盘 |
| 已有可用版本 | 直接返回，不联网 |
| zip 里带 `../` 路径 | 只取文件名，不会写到目录外 |

### 这个会话的限制

沙箱不允许在 `%LOCALAPPDATA%` 里**新建目录**（连空目录都是 WinError 5；已有文件能改），
所以验证时把 `LOCALAPPDATA` 指到工作区。真实桌面上 `%LOCALAPPDATA%` 可写，
引擎当初就装在那里。均衡/精准模式的**真实转换**仍未跑（要 2–3 GB GGUF），
一键装好 llama-server 之后再点转换时会自动下模型。

另外：界面截图在这个会话里抓不到（PowerShell 截屏进程被限制），配色/显隐用控件属性验过
（见上一节）。
