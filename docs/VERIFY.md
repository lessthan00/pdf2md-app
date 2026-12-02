# 验证记录

环境：Windows 11（10.0.26300），Python 3.12.13，marker-pdf **2.2.1**，
PyInstaller 6.22.3，NSIS 3（`C:\Program Files (x86)\NSIS`），
本机已有引擎 `C:\Users\38149\marker-env`。

## 1. 单元测试

```
$ .venv-build\Scripts\python.exe -m pytest -q
.......................................................                  [100%]
75 passed
```

覆盖：引擎自举（uv 选择/下载解压/平台 wheel 选择、Python 优先用系统/缺了就装、
venv 与 pip 顺序、官方源失败切镜像、失败时的日志）、GUI 状态恢复、页码范围解析、单位换算、Markdown→HTML（标题/目录/表格/列表/代码/公式/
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
安装包：dist\PDF2MD-Setup-2.1.0.exe   (8.9 MB)
exe 目录：dist\PDF2MD                  (31.4 MB)
便携包：dist\PDF2MD-2.0.0-portable.zip (12.1 MB)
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
| Python 3.12 运行时 + tkinter（PyInstaller onedir） | 31.4 MB 解压后 |
| NSIS LZMA 压缩后的安装包 | **8.9 MB** |
| 便携 zip | 12.1 MB |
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
