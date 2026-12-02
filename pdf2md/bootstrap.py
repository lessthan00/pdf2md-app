"""引擎自举：uv → Python → 独立环境 → marker-pdf。

原则：**不假设目标机器上有 Python、pip、uv 或 marker**。

    1. 找 uv（环境变量 / PATH / 数据目录 / 常见安装位置）；没有就下载。
       下载多来源：PyPI wheel（官方 / 清华 / 阿里）优先，GitHub release 兜底。
    2. 找可用的 Python（3.12 → 3.11 → 3.13 → 3.10，由 uv 找系统里的）；
       一个都没有就让 uv 自己装一个（python-build-standalone，约 30 MB）。
    3. `uv venv` 在数据目录里建独立环境（不动系统 Python）。
    4. `uv pip install marker-pdf`，PyPI 官方失败就换国内镜像。

每一步都往 on_log 丢人能看懂的一行字，下载时通过 on_progress 报百分比。
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from .settings import data_dir

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[str, int, int], None]  # (阶段, 已下载百分比, 总字节)

# uv 的下载来源：PyPI wheel 里带 uv.exe（data/scripts/uv.exe），国内镜像可用
UV_JSON_MIRRORS = (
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


# ---------------------------------------------------------------- 基础工具
def _log(callback: LogCallback | None, text: str) -> None:
    if callback:
        callback(text)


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


def _stream(args: list[str], on_log: LogCallback | None,
            env: dict | None = None, timeout: float | None = None) -> int:
    """跑命令并把输出按行喂给日志（uv 的进度条也走这里）。"""
    _log(on_log, "$ " + " ".join(str(a) for a in args))
    try:
        proc = subprocess.Popen(
            [str(a) for a in args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=env or bootstrap_env(), **_no_window(),
        )
    except OSError as exc:
        _log(on_log, f"启动失败：{exc}")
        return 1

    started = time.time()
    assert proc.stdout is not None
    try:
        for raw in proc.stdout:
            line = raw.replace("\r", "").rstrip()
            if line.strip():
                _log(on_log, line)
            if timeout and time.time() - started > timeout:
                proc.kill()
                _log(on_log, "超时，已终止")
                break
    finally:
        proc.stdout.close()
    return proc.wait()


def probe_marker(python: str | Path) -> str | None:
    """这个解释器里有 marker-pdf 吗？返回版本号。"""
    path = Path(python)
    if not path.is_file() or path.stat().st_size == 0:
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


def _download(url: str, dest: Path, on_log: LogCallback | None,
              on_progress: ProgressCallback | None, stage: str) -> bool:
    _log(on_log, f"下载 {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "PDF2MD/2.0"})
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
        _log(on_log, f"下载失败：{exc}")
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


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
    return target if target.is_file() and _uv_ok(target) else None


def _wheel_for_platform(files: list[dict]) -> dict | None:
    machine = platform.machine().upper()
    suffix = "win_arm64.whl" if machine == "ARM64" else "win_amd64.whl"
    for entry in files:
        if entry.get("filename", "").endswith(suffix):
            return entry
    return None


def ensure_uv(on_log: LogCallback | None = None,
              on_progress: ProgressCallback | None = None) -> Path | None:
    """有 uv 就用，没有就下载一个（约 16 MB）。"""
    existing = find_uv()
    if existing:
        _log(on_log, f"使用已有的 uv：{existing}")
        return existing

    _log(on_log, "没有找到 uv，开始下载（约 16 MB）")
    dest_dir = uv_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pdf2md-uv-") as tmp:
        tmp_dir = Path(tmp)

        # 来源一：PyPI wheel（官方 + 国内镜像）
        for mirror in UV_JSON_MIRRORS:
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(mirror, headers={"User-Agent": "PDF2MD/2.0"}),
                    timeout=60,
                ) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                _log(on_log, f"取 uv 版本信息失败（{mirror}）：{exc}")
                continue
            entry = _wheel_for_platform(payload.get("urls") or [])
            if not entry:
                _log(on_log, f"{mirror} 没有 Windows 的 uv wheel")
                continue
            archive = tmp_dir / entry["filename"]
            if not _download(entry["url"], archive, on_log, on_progress, "下载 uv"):
                continue
            found = _extract_uv(archive, dest_dir)
            if found:
                _log(on_log, f"uv 就绪：{found}")
                return found
            _log(on_log, "uv 解压/自检失败，换下一个来源")

        # 来源二：GitHub release（只要 latest 资产的固定地址）
        arch = UV_GITHUB_ARCH.get(platform.machine().upper(), UV_GITHUB_ARCH["AMD64"])
        archive = tmp_dir / "uv.zip"
        if _download(UV_GITHUB_ZIP.format(arch=arch), archive, on_log, on_progress, "下载 uv"):
            found = _extract_uv(archive, dest_dir)
            if found:
                _log(on_log, f"uv 就绪：{found}")
                return found

    _log(on_log, "uv 自动准备失败。可以手动装一个：https://docs.astral.sh/uv/")
    return None


# ---------------------------------------------------------------- 2. 找/装 Python
def debug_report() -> list[str]:
    """把自举相关的环境信息打出来，排查"为什么没找到 Python"用。"""
    lines: list[str] = []
    uv = find_uv()
    lines.append(f"uv: {uv}")
    lines.append(f"PATH: {os.environ.get('PATH', '')[:400]}")
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "uv" / "cache"
    lines.append(f"cache: {cache} exists={cache.is_dir()}")
    for probe in (cache / ".lock", cache / ".writeprobe"):
        try:
            if probe.name == ".writeprobe":
                probe.write_bytes(b"x")
                probe.unlink()
                lines.append(f"写 {probe.name}: OK")
            else:
                with open(probe, "ab"):
                    lines.append(f"写 {probe.name}: OK")
        except OSError as exc:
            lines.append(f"写 {probe.name}: 失败 {type(exc).__name__}: {exc}")
    lines.append(f"UV_CACHE_DIR={os.environ.get('UV_CACHE_DIR')}")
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
                  on_progress: ProgressCallback | None = None) -> str | None:
    """先找系统里的 Python；一个都没有就让 uv 装一个 3.12。"""
    for version in PYTHON_PREFERENCE:
        path = _uv_find_python(uv, version)
        if path:
            _log(on_log, f"使用已有 Python {version}：{path}")
            return path

    _log(on_log, "本机没有可用的 Python，正在用 uv 安装 Python 3.12（约 30 MB）")
    _progress(on_progress, "安装 Python", 0, 0)
    code = _stream([str(uv), "python", "install", "3.12"], on_log, timeout=1800)
    if code != 0:
        _log(on_log, f"Python 安装失败（uv 退出码 {code}），换个网络环境再试")
        return None
    path = _uv_find_python(uv, "3.12")
    if not path:
        _log(on_log, "uv 说装好了，但找不到 3.12 解释器")
        return None
    _log(on_log, f"Python 就绪：{path}")
    return path


# ---------------------------------------------------------------- 3+4. 环境与 marker
def install_engine(target: Path, on_log: LogCallback | None = None,
                   on_progress: ProgressCallback | None = None,
                   python: str | None = None) -> bool:
    """在 target 下准备好可直接用的 marker 环境。成功返回 True。"""
    target = Path(target)
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".write-probe"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        _log(on_log, f"目录不可写：{target}（{exc}）。换一个有写权限的位置，或用便携模式")
        return False

    python_exe = target / "Scripts" / "python.exe"

    version = probe_marker(python_exe)
    if version:
        _log(on_log, f"这个目录里已经有 marker-pdf {version}")
        return True

    uv = ensure_uv(on_log, on_progress)
    if uv is None:
        _log(on_log, "没有可用的 uv，无法自动准备引擎")
        return False

    interpreter = python or ensure_python(uv, on_log, on_progress)
    if not interpreter:
        return False

    if not python_exe.is_file():
        _log(on_log, f"① 建独立环境：{target}")
        code = _stream([str(uv), "venv", str(target), "--python", interpreter], on_log, timeout=600)
        if code != 0 or not python_exe.is_file():
            _log(on_log, f"建环境失败（uv 退出码 {code}）")
            return False
    python_exe = target / "Scripts" / "python.exe"

    _log(on_log, "② 安装 marker-pdf（含 onnxruntime/opencv 等，约 500 MB，取决于网络）")
    last_error = ""
    for index in PYPI_INDEXES:
        code = _stream(
            [str(uv), "pip", "install", "--python", str(python_exe),
             "marker-pdf", "--index-url", index],
            on_log, timeout=3600,
        )
        version = probe_marker(python_exe)
        if code == 0 and version:
            _log(on_log, f"③ 完成：marker-pdf {version}，环境在 {target}")
            return True
        last_error = f"uv 退出码 {code}"
        _log(on_log, f"用 {index} 没装成（{last_error}），换下一个源…")

    _log(on_log, f"marker-pdf 安装失败：{last_error}")
    return False


def bootstrap(target: Path | None = None, on_log: LogCallback | None = None,
              on_progress: ProgressCallback | None = None) -> tuple[Path | None, str | None]:
    """一站式准备：返回 (python 路径, 错误说明)。"""
    target = Path(target) if target else data_dir() / "engine"
    ok = install_engine(target, on_log, on_progress)
    python_exe = target / "Scripts" / "python.exe"
    if ok:
        return python_exe, None
    return None, "引擎准备失败，详情见日志"
