"""引擎自举：uv → Python → 独立环境 → marker-pdf。

原则：**不假设目标机器上有 Python、pip、uv 或 marker**，每一步都做校验和兜底。

    uv      有就用；没有就从 PyPI wheel（官方/清华/阿里）或 GitHub 下载，
            校验大小 + MZ 头 + 能不能跑，最多试 3 个来源。
    Python  优先用系统里的 3.12/3.11/3.13/3.10；一个都没有（或系统解释器
            建不了 venv，比如 32 位/Store 版）就让 uv 自带 Python 顶上。
    venv    在引擎目录里建独立环境，不碰系统 Python。
    marker  `uv pip install`，**只有网络类错误才换源**；磁盘满/权限错直接报错。
            装完校验版本 ≥ 2.0，否则当作镜像源太旧继续换源。

可恢复性：
    * 引擎目录里有 `.bootstrap-state.json` 记录阶段，中断后重进可以续装
      （venv 已经建好的话不会重来一遍）。
    * 安装失败会清掉半成品目录，避免下次在脏环境里重试。
    * 开始前检查磁盘余量，不够 1.2 GB 直接提示，不会装到一半 ENOSPC。
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from . import runlog
from .settings import data_dir, probe_writable

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[str, int, int], None]  # (阶段, 百分比, 总字节)

STATE_FILE = ".bootstrap-state.json"
MIN_UV_BYTES = 1_000_000          # 正常 uv.exe 30 MB 左右，1 MB 以下肯定是坏文件
REQUIRED_FREE_BYTES = 1_200 * 1024 * 1024   # 引擎 + 依赖，留点余量
MAX_UV_SOURCES = 3
MIN_MARKER_VERSION = (2, 0)

# uv 的下载来源：PyPI wheel 里带 uv.exe（data/scripts/uv.exe），国内镜像可用
UV_JSON_SOURCES = (
    "https://pypi.org/pypi/uv/json",
    "https://pypi.tuna.tsinghua.edu.cn/pypi/uv/json",
    "https://mirrors.aliyun.com/pypi/uv/json",
)
UV_GITHUB_ZIP = "https://github.com/astral-sh/uv/releases/latest/download/uv-{arch}.zip"
UV_GITHUB_ARCH = {"AMD64": "x86_64-pc-windows-msvc", "ARM64": "aarch64-pc-windows-msvc"}

# marker-pdf 的安装源，按顺序试
PYPI_INDEXES = (
    "https://pypi.org/simple",
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple",
)

PYTHON_PREFERENCE = ("3.12", "3.11", "3.13", "3.10")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

NETWORK_HINTS = (
    "could not resolve", "temporary failure", "name or service not known",
    "timed out", "timeout", "connection refused", "connection reset",
    "network is unreachable", "no route to host", "ssl", "certificate",
    "proxy", "error sending request", "dns error", "failed to fetch",
    "bad gateway", "service unavailable", "gateway timeout",
)
DISK_HINTS = ("no space left", "not enough space", "enospc", "disk full", "磁盘空间")


# ---------------------------------------------------------------- 基础工具
def _log(on_log: LogCallback | None) -> LogCallback:
    """统一出口：同时写运行日志文件和界面日志（幂等，重复包装不会写两遍）。"""
    if on_log is None:
        return runlog.make_callback(None)
    if getattr(on_log, "_pdf2md_runlog", False):
        return on_log
    wrapped = runlog.make_callback(on_log)
    wrapped._pdf2md_runlog = True  # type: ignore[attr-defined]
    return wrapped


def _progress(callback: ProgressCallback | None, stage: str, pct: int, total: int) -> None:
    if callback:
        callback(stage, pct, total)


def _no_window() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}


def uv_dir() -> Path:
    """放自下载 uv 的目录（只算路径，需要下载时才建）。"""
    return data_dir() / "bin"


def bootstrap_env() -> dict:
    """uv 子进程的环境：UTF-8、慢网多等一会儿、别用硬链接（跨盘会失败）。"""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("UV_HTTP_TIMEOUT", "300")
    env.setdefault("UV_LINK_MODE", "copy")
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    return env


def _stream_capture(args: list[str], on_log: LogCallback | None,
                    env: dict | None = None, timeout: float | None = None,
                    tail_lines: int = 40) -> tuple[int, list[str]]:
    """跑命令：输出实时进日志，同时留最后几十行用于判断失败原因。"""
    on_log = on_log or (lambda text: runlog.write(text))
    on_log("$ " + " ".join(str(a) for a in args))
    try:
        proc = subprocess.Popen(
            [str(a) for a in args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=env or bootstrap_env(), **_no_window(),
        )
    except OSError as exc:
        on_log(f"启动失败：{exc}")
        return 1, [str(exc)]

    tail: list[str] = []
    started = time.time()
    assert proc.stdout is not None
    try:
        for raw in proc.stdout:
            line = raw.replace("\r", "").rstrip()
            if not line.strip():
                continue
            tail.append(line)
            if len(tail) > tail_lines:
                del tail[0]
            on_log(line)
            if timeout and time.time() - started > timeout:
                proc.kill()
                on_log("超时，已终止")
                tail.append("timeout")
                break
    finally:
        proc.stdout.close()
    return proc.wait(), tail


def _stream(args: list[str], on_log: LogCallback | None,
            env: dict | None = None, timeout: float | None = None) -> int:
    return _stream_capture(args, on_log, env, timeout)[0]


def _classify(tail: list[str]) -> str:
    """把失败分成 network / disk / other —— 只有 network 才值得换源。"""
    text = " ".join(tail).lower()
    if any(hint in text for hint in DISK_HINTS):
        return "disk"
    if any(hint in text for hint in NETWORK_HINTS):
        return "network"
    return "other"


def _reason_line(tail: list[str], limit: int = 220) -> str:
    for line in reversed(tail):
        clean = line.strip()
        if clean and not clean.startswith("$ "):
            return clean[:limit]
    return "（没有输出）"


def free_bytes(path: Path | str) -> int | None:
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def _require_space(path: Path, need: int, on_log: LogCallback) -> bool:
    free = free_bytes(path)
    if free is None:
        return True
    if free < need:
        on_log(f"磁盘空间不足：剩余 {free / 1024 / 1024:.0f} MB，装引擎至少需要 "
               f"{need / 1024 / 1024:.0f} MB。清理一下磁盘或换个引擎目录再试")
        return False
    return True


# ---------------------------------------------------------------- 断点状态
def state_path(target: Path | str) -> Path:
    """状态文件放在引擎目录**旁边**：目录里多一个文件会让 `uv venv` 拒绝创建。"""
    target = Path(target)
    return target.parent / f".{target.name}{STATE_FILE}"


def read_state(target: Path | str) -> dict | None:
    """上一次准备到哪了；没有/坏了就返回 None。"""
    try:
        raw = json.loads(state_path(target).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_state(target: Path, **fields) -> None:
    state = read_state(target) or {}
    state.update(fields)
    state["updated"] = time.time()
    path = state_path(target)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


# ---------------------------------------------------------------- 探测
def probe_marker(python: str | Path) -> str | None:
    """这个解释器里有 marker-pdf 吗？返回版本号。"""
    path = Path(python)
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return None
    except OSError:
        return None
    code = "import importlib.metadata as m;print(m.version('marker-pdf'))"
    try:
        result = subprocess.run(
            [str(path), "-c", code], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90, env=bootstrap_env(),
            **_no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (result.stdout or "").strip().splitlines()
    if result.returncode == 0 and lines and lines[-1][:1].isdigit():
        return lines[-1].strip()
    return None


IMPORT_CHECK = "import marker.converters.pdf, marker.models, marker.renderers.markdown"


def marker_importable(python: str | Path) -> bool:
    """元数据在不代表能跑：真 import 一遍核心模块（半个环境会在这里露馅）。"""
    path = Path(python)
    if not path.is_file():
        return False
    try:
        result = subprocess.run([str(path), "-c", IMPORT_CHECK], capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=180, env=bootstrap_env(), **_no_window())
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def parse_version(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in (text or "").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _uv_ok(uv: Path) -> bool:
    try:
        result = subprocess.run([str(uv), "--version"], capture_output=True, text=True,
                                timeout=30, env=bootstrap_env(), **_no_window())
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


# ---------------------------------------------------------------- 1. 找/装 uv
def find_uv() -> Path | None:
    candidates = [
        os.environ.get("PDF2MD_UV"),
        shutil.which("uv"),
        uv_dir() / ("uv.exe" if os.name == "nt" else "uv"),
        Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv"),
        Path.home() / ".cargo" / "bin" / ("uv.exe" if os.name == "nt" else "uv"),
    ]
    for raw in candidates:
        if not raw:
            continue
        path = Path(raw).expanduser()
        if path.is_file() and _uv_ok(path):
            return path
    return None


def _download(url: str, dest: Path, on_log: LogCallback,
              on_progress: ProgressCallback | None, stage: str) -> bool:
    on_log(f"下载 {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "PDF2MD/2.1"})
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(request, timeout=120) as response, open(tmp, "wb") as handle:
            total = int(response.headers.get("Content-Length") or 0)
            got = 0
            last = -1
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                handle.write(chunk)
                got += len(chunk)
                if total:
                    pct = int(got * 100 / total)
                    if pct != last:
                        last = pct
                        _progress(on_progress, stage, pct, total)
        tmp.replace(dest)
        return True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        on_log(f"下载失败：{exc}")
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _valid_uv(path: Path) -> bool:
    """下载来的东西先当可疑文件：大小、PE 头、能不能跑，三关都过才用。"""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size < MIN_UV_BYTES:
        return False
    try:
        with open(path, "rb") as handle:
            if handle.read(2) != b"MZ":
                return False
    except OSError:
        return False
    return _uv_ok(path)


def _extract_uv(archive: Path, dest_dir: Path) -> Path | None:
    """从 wheel（data/scripts/uv.exe）或 GitHub zip（uv.exe）里取出 uv.exe。"""
    target = dest_dir / "uv.exe"
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            member = next(
                (n for n in names if n.endswith("data/scripts/uv.exe")),
                None,
            ) or next((n for n in names if n.rsplit("/", 1)[-1] == "uv.exe"), None)
            if member is None:
                return None
            with bundle.open(member) as source, open(target, "wb") as out:
                while True:
                    chunk = source.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
    except (zipfile.BadZipFile, OSError):
        return None
    if not _valid_uv(target):
        try:
            target.unlink()
        except OSError:
            pass
        return None
    return target


def _wheel_for_platform(files: list[dict]) -> dict | None:
    machine = platform.machine().upper()
    suffix = "win_arm64.whl" if machine == "ARM64" else "win_amd64.whl"
    for entry in files:
        if entry.get("filename", "").endswith(suffix):
            return entry
    return None


def ensure_uv(on_log: LogCallback | None = None,
              on_progress: ProgressCallback | None = None) -> Path | None:
    """有 uv 就用，没有就下载一个（约 16 MB）。最多试 MAX_UV_SOURCES 个来源。"""
    log = _log(on_log)
    existing = find_uv()
    if existing:
        log(f"使用已有的 uv：{existing}")
        return existing

    log("没有找到 uv，开始下载（约 16 MB）")
    dest_dir = uv_dir()
    if not probe_writable(dest_dir):
        log(f"uv 目录不可写：{dest_dir}（检查权限或用便携模式）")
        return None

    arch = UV_GITHUB_ARCH.get(platform.machine().upper(), UV_GITHUB_ARCH["AMD64"])
    sources: list[tuple[str, str]] = [(mirror, "pypi") for mirror in UV_JSON_SOURCES]
    sources.append((UV_GITHUB_ZIP.format(arch=arch), "github"))
    sources = sources[:MAX_UV_SOURCES]

    for index, (source, kind) in enumerate(sources, start=1):
        log(f"uv 来源 {index}/{len(sources)}：{source}")
        if kind == "pypi":
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(source, headers={"User-Agent": "PDF2MD/2.1"}),
                    timeout=60,
                ) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                log(f"  取版本信息失败：{exc}")
                continue
            entry = _wheel_for_platform(payload.get("urls") or [])
            if not entry:
                log("  这个源没有 Windows 的 uv wheel")
                continue
            archive = dest_dir / entry["filename"]
            if not _download(entry["url"], archive, log, on_progress, "下载 uv"):
                continue
        else:
            archive = dest_dir / "uv-github.zip"
            if not _download(source, archive, log, on_progress, "下载 uv"):
                continue

        found = _extract_uv(archive, dest_dir)
        try:
            archive.unlink()
        except OSError:
            pass
        if found:
            log(f"uv 就绪：{found}")
            return found
        log("  文件校验没过（大小/PE 头/启动），换下一个来源")

    log("uv 自动准备失败。可以手动装一个后重试：https://docs.astral.sh/uv/")
    return None


# ---------------------------------------------------------------- 2. 找/装 Python
def _uv_find_python(uv: Path, version: str) -> str | None:
    try:
        result = subprocess.run(
            [str(uv), "python", "find", "--no-project", version],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=bootstrap_env(), **_no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in reversed((result.stdout or "").strip().splitlines()):
        candidate = line.strip()
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def ensure_python(uv: Path, on_log: LogCallback | None = None,
                  on_progress: ProgressCallback | None = None,
                  force: bool = False) -> str | None:
    """先找系统里的 Python；force=True 或一个都没有就让 uv 装 3.12。"""
    log = _log(on_log)
    if not force:
        for version in PYTHON_PREFERENCE:
            path = _uv_find_python(uv, version)
            if path:
                log(f"使用已有 Python {version}：{path}")
                return path
        log("本机没有可用的 Python")
    else:
        log("改用 uv 自带的 Python")

    log("正在用 uv 安装 Python 3.12（约 30 MB）")
    _progress(on_progress, "安装 Python", 0, 0)
    code, tail = _stream_capture([str(uv), "python", "install", "3.12"], log, timeout=1800)
    if code != 0:
        reason = _classify(tail)
        if reason == "network":
            log("Python 下载失败（网络问题），换个网络再试")
        else:
            log(f"Python 安装失败（uv 退出码 {code}）：{_reason_line(tail)}")
        return None
    path = _uv_find_python(uv, "3.12")
    if not path:
        log("uv 说装好了，但找不到 3.12 解释器")
        return None
    log(f"Python 就绪：{path}")
    return path


# ---------------------------------------------------------------- 3+4. 环境与 marker
def _cleanup(target: Path, log: LogCallback) -> None:
    """删掉半成品环境，别让下次在脏环境里重试。"""
    try:
        shutil.rmtree(target, ignore_errors=False)
        log("已清理半成品引擎目录（下次会从头装）")
    except OSError as exc:
        log(f"清理半成品目录失败：{exc}；建议手动删除 {target}")


INTERPRETER_HINTS = (
    "unsupported", "interpreter", "unsuitable", "no interpreter",
    "windows store", "32-bit", "python3.dll", "requires-python",
)


def _venv_cmd(uv: Path, target: Path, interpreter: str) -> list[str]:
    cmd = [str(uv), "venv", str(target), "--python", interpreter]
    if target.exists() and not (target / "Scripts" / "python.exe").is_file():
        # 目录在（多半是上次留下的半成品或我们建的空目录），让 uv 覆盖
        cmd.append("--clear")
    return cmd


def _make_venv(uv: Path, target: Path, interpreter: str, log: LogCallback,
               on_progress: ProgressCallback | None) -> bool:
    python_exe = target / "Scripts" / "python.exe"
    code, tail = _stream_capture(_venv_cmd(uv, target, interpreter), log, timeout=600)
    if code == 0 and python_exe.is_file():
        return True
    log(f"建环境失败（uv 退出码 {code}）：{_reason_line(tail)}")

    text = " ".join(tail).lower()
    if not any(hint in text for hint in INTERPRETER_HINTS):
        return False    # 不是解释器的问题，换解释器也没用

    # 系统 Python 可能是 32 位 / Store 版：换 uv 自带的再试一次
    managed = ensure_python(uv, log, on_progress, force=True)
    if managed and Path(managed) != Path(interpreter):
        code, tail = _stream_capture(_venv_cmd(uv, target, managed), log, timeout=600)
        if code == 0 and python_exe.is_file():
            return True
        log(f"用 uv 自带 Python 建环境也失败：{_reason_line(tail)}")
    return False


def install_engine(target: Path, on_log: LogCallback | None = None,
                   on_progress: ProgressCallback | None = None,
                   python: str | None = None, fresh: bool = False) -> bool:
    """在 target 下准备好可直接用的 marker 环境。成功返回 True。"""
    target = Path(target)
    log = _log(on_log)

    if not probe_writable(target):
        log(f"目录不可写：{target}。请在“引擎设置”里换一个目录，或用便携模式")
        return False

    python_exe = target / "Scripts" / "python.exe"
    version = probe_marker(python_exe)
    if version and not fresh:
        if marker_importable(python_exe):
            log(f"这个目录里已经有 marker-pdf {version}，导入正常")
            _write_state(target, stage="done", marker_version=version)
            return True
        log(f"这个目录里有 marker-pdf {version}，但导入失败（上次可能装到一半），继续修")

    previous = read_state(target)
    if fresh:
        log("按要求重建引擎，先清掉旧目录")
        _cleanup(target, log)
        target.mkdir(parents=True, exist_ok=True)
    elif previous and previous.get("stage") not in (None, "done"):
        log(f"检测到上次准备中断（阶段：{previous.get('stage')}），继续接上")

    if not _require_space(target, REQUIRED_FREE_BYTES, log):
        _write_state(target, stage="error", error="disk-space")
        return False

    uv = ensure_uv(log, on_progress)
    if uv is None:
        _write_state(target, stage="error", error="uv")
        log("没有可用的 uv，无法自动准备引擎")
        return False

    interpreter = python or ensure_python(uv, log, on_progress)
    if not interpreter:
        _write_state(target, stage="error", error="python")
        return False

    if fresh or not python_exe.is_file():
        _write_state(target, stage="venv", uv=str(uv), python=str(interpreter))
        log(f"① 建独立环境：{target}")
        if not _make_venv(uv, target, interpreter, log, on_progress):
            _cleanup(target, log)
            _write_state(target, stage="error", error="venv")
            return False
    python_exe = target / "Scripts" / "python.exe"

    _write_state(target, stage="pip", index="")
    log("② 安装 marker-pdf（含 onnxruntime/opencv 等，约 500 MB，取决于网络）")
    last_reason = "未尝试"
    for index in PYPI_INDEXES:
        _write_state(target, stage="pip", index=index)
        code, tail = _stream_capture(
            [str(uv), "pip", "install", "--python", str(python_exe),
             "marker-pdf", "--index-url", index],
            log, timeout=3600,
        )
        installed = probe_marker(python_exe)
        if code == 0 and installed and not marker_importable(python_exe):
            last_reason = f"装上了但导入失败：{installed}"
            log(f"  {index} 装上了 marker-pdf {installed}，但导入失败，换下一个源")
            continue
        if code == 0 and installed:
            if parse_version(installed) >= MIN_MARKER_VERSION:
                _write_state(target, stage="done", marker_version=installed, index=index)
                log(f"③ 完成：marker-pdf {installed}，环境在 {target}")
                return True
            last_reason = f"装到的版本太旧：{installed}（< 2.0）"
            log(f"  {index} 装到 {installed}，太旧（可能镜像未同步），换下一个源")
            continue

        reason = _classify(tail)
        detail = _reason_line(tail)
        last_reason = f"{reason}: {detail}"
        if reason == "network":
            log(f"  {index} 网络失败（{detail}），换下一个源")
            continue
        if reason == "disk":
            log("安装中止：磁盘空间不足")
            _cleanup(target, log)
            _write_state(target, stage="error", error="disk-space")
            return False
        # 非网络问题换源没用，直接报原始错误
        log(f"安装失败（不是网络问题，不换源）：{detail}")
        _cleanup(target, log)
        _write_state(target, stage="error", error=detail)
        return False

    log(f"所有源都没装成，最后一次原因：{last_reason}")
    _cleanup(target, log)
    _write_state(target, stage="error", error=last_reason)
    return False


def bootstrap(target: Path | None = None, on_log: LogCallback | None = None,
              on_progress: ProgressCallback | None = None,
              fresh: bool = False) -> tuple[Path | None, str | None]:
    """一站式准备：返回 (python 路径, 错误说明)。"""
    target = Path(target) if target else data_dir() / "engine"
    ok = install_engine(target, on_log, on_progress, fresh=fresh)
    python_exe = target / "Scripts" / "python.exe"
    if ok:
        return python_exe, None
    return None, "引擎准备失败，详情见日志"


def debug_report() -> list[str]:
    """把自举相关的环境信息打出来，排查"为什么没找到 Python"用。"""
    lines: list[str] = []
    uv = find_uv()
    lines.append(f"uv: {uv}")
    lines.append(f"PATH: {os.environ.get('PATH', '')[:400]}")
    lines.append(f"data_dir: {data_dir()} writable={probe_writable(data_dir())}")
    if uv:
        for version in PYTHON_PREFERENCE:
            try:
                result = subprocess.run(
                    [str(uv), "python", "find", "--no-project", version],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=60, env=bootstrap_env(), **_no_window(),
                )
                lines.append(
                    f"find {version}: rc={result.returncode} "
                    f"out={result.stdout.strip()[:200]!r} err={result.stderr.strip()[:200]!r}"
                )
            except (OSError, subprocess.SubprocessError) as exc:
                lines.append(f"find {version}: 异常 {type(exc).__name__}: {exc}")
    return lines
