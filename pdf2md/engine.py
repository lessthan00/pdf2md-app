"""marker 引擎：发现、探测、安装，以及跑一次转换的子进程任务。

设计要点（也是安装包能做小的原因）：
* 引擎不在安装包里。GUI 只负责找到用户机器上已有的 marker，或者用 uv
  在独立环境里现装（默认装到数据目录，不动系统 Python）。
* 模型也不在安装包里。第一次转换时由 marker / indra 自己从 Hugging Face
  下载到用户缓存，进度经 worker 的 JSON 事件回传到界面。
* 转换永远在独立进程里跑：GUI 进程不被 torch/onnx 的全局状态污染，
  取消就是杀进程，崩溃也不会带走界面。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import APP_ROOT
from .settings import data_dir

EventCallback = Callable[[dict], None]
LogCallback = Callable[[str], None]

PYTHON_ENV_FLAGS = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _no_window() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}


def engine_env() -> dict:
    """给引擎子进程的环境：UTF-8、不抢线程、不打乱用户缓存位置。"""
    env = dict(os.environ)
    env.update(PYTHON_ENV_FLAGS)
    env["TOKENIZERS_PARALLELISM"] = "false"
    env["GRPC_VERBOSITY"] = "ERROR"
    env["GLOG_minloglevel"] = "2"
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    return env


@dataclass
class Engine:
    """一个可用的 marker 引擎（本质是某个 Python 解释器）。"""

    python: Path
    source: str = ""
    version: str = ""

    @property
    def label(self) -> str:
        version = f"marker {self.version}" if self.version else "marker"
        return f"{version} · {self.source}" if self.source else version

    @property
    def marker_home(self) -> Path:
        return self.python.parent.parent


# ---------------------------------------------------------------- 探测缓存
_probe_cache: dict[tuple[str, float], str | None] = {}
_probe_lock = threading.Lock()


def _python_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def probe_version(python: str | Path) -> str | None:
    """问解释器要 marker-pdf 的版本号；拿不到就是没有或者坏了。"""
    path = Path(python)
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return None
    except OSError:
        return None

    key = (str(path.resolve()), _python_mtime(path))
    with _probe_lock:
        if key in _probe_cache:
            return _probe_cache[key]

    code = "import importlib.metadata as m;print(m.version('marker-pdf'))"
    try:
        result = subprocess.run(
            [str(path), "-c", code],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=engine_env(), **_no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        version = None
    else:
        output = (result.stdout or "").strip().splitlines()
        version = output[-1].strip() if result.returncode == 0 and output else None
        if version and not version[0].isdigit():
            version = None

    with _probe_lock:
        _probe_cache[key] = version
    return version


def probe_engine(python: str | Path) -> bool:
    return probe_version(python) is not None


def _candidates(preferred: str | Path | None) -> Iterable[tuple[Path, str]]:
    seen: set[str] = set()

    def pick(path: Path | str | None, source: str):
        if not path:
            return None
        candidate = Path(path).expanduser()
        if candidate.is_dir():
            for name in ("python.exe", "python"):
                if (candidate / name).is_file():
                    candidate = candidate / name
                    break
            else:
                if (candidate / "Scripts" / "python.exe").is_file():
                    candidate = candidate / "Scripts" / "python.exe"
        key = str(candidate).lower()
        if key in seen:
            return None
        seen.add(key)
        return candidate, source

    yield from filter(None, (
        pick(os.environ.get("PDF2MD_ENGINE_PYTHON"), "环境变量 PDF2MD_ENGINE_PYTHON"),
        pick(preferred, "设置的路径"),
        pick(data_dir() / "engine", "本程序自动安装的引擎"),
        pick(Path.home() / "marker-env", "用户目录 marker-env"),
        pick(sys.executable, "当前解释器"),
        pick(shutil.which("python"), "PATH 里的 python"),
        pick(shutil.which("python3"), "PATH 里的 python3"),
    ))


def discover_engine(preferred: str | Path | None = None) -> Engine | None:
    """按优先级找引擎：指定路径 → 自动安装的 → marker-env → 当前/PATH 解释器。"""
    for path, source in _candidates(preferred):
        version = probe_version(path)
        if version:
            return Engine(python=path, source=source, version=version)
    return None


def uv_path() -> str | None:
    """找一个可用的 uv（自动安装引擎要用）。"""
    found = shutil.which("uv")
    if found:
        return found
    guesses = [
        Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv"),
        Path.home() / ".cargo" / "bin" / ("uv.exe" if os.name == "nt" else "uv"),
    ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        guesses.insert(0, Path(local) / "uv" / "uv.exe")
    for guess in guesses:
        if guess.is_file():
            return str(guess)
    return None


def _stream(args: list[str], on_log: LogCallback | None, timeout: float | None = None) -> int:
    """把子进程输出按行喂给界面日志。"""
    try:
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=engine_env(), **_no_window(),
        )
    except OSError as exc:
        if on_log:
            on_log(f"启动失败：{exc}")
        return 1

    assert proc.stdout is not None
    started = time.time()
    try:
        for raw in proc.stdout:
            line = raw.replace("\r", "").rstrip()
            if line.strip() and on_log:
                on_log(line)
            if timeout and time.time() - started > timeout:
                proc.kill()
                if on_log:
                    on_log("超时，已终止")
                break
    finally:
        proc.stdout.close()
    return proc.wait()


def install_engine(uv: str, target: Path, on_log: LogCallback | None = None) -> bool:
    """用 uv 在 target 下建独立环境并装 marker-pdf（联网，几百 MB）。"""
    target = Path(target)
    python = target / "Scripts" / "python.exe"

    def log(text: str) -> None:
        if on_log:
            on_log(text)

    if python.is_file() and probe_engine(python):
        log("这个目录里已经有可用的 marker 了")
        return True

    log(f"① 建独立环境：{target}")
    if not (target / "Scripts" / "python.exe").is_file():
        code = _stream([uv, "venv", str(target), "--python", "3.12"], log)
        if code != 0:
            log(f"建环境失败（uv 退出码 {code}）")
            return False
    python = target / "Scripts" / "python.exe"
    if not python.is_file():
        log("环境里没有 python.exe，可能 uv 版本太老")
        return False

    log("② 安装 marker-pdf（首次约 300–600 MB，取决于网络）")
    code = _stream([uv, "pip", "install", "--python", str(python), "marker-pdf"], log)
    if code != 0:
        log(f"安装失败（uv 退出码 {code}）")
        return False

    log("③ 验证")
    version = probe_version(python)
    if version:
        log(f"完成：marker-pdf {version}")
        return True
    log("安装后仍探测不到 marker-pdf，请查看上面的输出")
    return False


def worker_script() -> Path | None:
    """转换 worker 的位置：打包后在 _MEIPASS/worker，源码运行时在工程根/worker。"""
    for candidate in (
        APP_ROOT / "worker" / "marker_worker.py",
        Path(__file__).resolve().parents[1] / "worker" / "marker_worker.py",
    ):
        if candidate.is_file():
            return candidate
    return None


class ConversionJob:
    """一次（单文件）转换：起 worker 进程，转发事件，收集输出。"""

    def __init__(
        self,
        engine: Engine,
        source: Path | str,
        out_root: Path | str,
        *,
        mode: str = "fast",
        pages: list[int] | None = None,
        no_images: bool = False,
        keep_headers_footers: bool = False,
        on_event: EventCallback | None = None,
        on_log: LogCallback | None = None,
    ) -> None:
        self.engine = engine
        self.source = Path(source).expanduser().resolve()
        self.out_root = Path(out_root).expanduser().resolve()
        self.out_dir = self.out_root / self.source.stem
        self.mode = mode
        self.pages = list(pages or [])
        self.no_images = no_images
        self.keep_headers_footers = keep_headers_footers
        self.on_event = on_event
        self.on_log = on_log

        self.outputs: list[Path] = []
        self.error: str | None = None
        self.returncode: int | None = None
        self.page_count = 0
        self._proc: subprocess.Popen | None = None
        self._cancel = threading.Event()
        self._tail: deque[str] = deque(maxlen=60)
        self._lock = threading.Lock()

    # ------------------------------------------------------------- 生命周期
    def run(self) -> int:
        worker = worker_script()
        if worker is None:
            self.error = "找不到 worker/marker_worker.py（安装包不完整？）"
            return 3

        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            args = [
                str(self.engine.python), "-u", str(worker),
                "--source", str(self.source),
                "--out-dir", str(self.out_dir),
                "--mode", self.mode,
            ]
            if self.pages:
                args += ["--pages", ",".join(str(page) for page in self.pages)]
            if self.no_images:
                args.append("--no-images")
            if self.keep_headers_footers:
                args.append("--keep-headers")

            proc = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, env=engine_env(),
                cwd=str(worker.parent), **_no_window(),
            )
        except OSError as exc:
            self.error = f"启动引擎失败：{exc}"
            return 3

        self._proc = proc
        readers = [
            threading.Thread(target=self._read_stdout, args=(proc,), daemon=True),
            threading.Thread(target=self._read_stderr, args=(proc,), daemon=True),
        ]
        for thread in readers:
            thread.start()

        try:
            code = proc.wait()
        except KeyboardInterrupt:  # pragma: no cover
            self.cancel()
            code = proc.wait()

        for thread in readers:
            thread.join(timeout=3.0)

        with self._lock:
            self.returncode = code

        if self._cancel.is_set():
            self.error = self.error or "已取消"
            return 130
        if code != 0 and not self.error:
            tail = "\n".join(list(self._tail)[-8:]).strip()
            self.error = tail or f"引擎异常退出（退出码 {code}）"
        if code == 0 and not self.outputs:
            found = sorted(p for p in self.out_dir.glob("*.md"))
            self.outputs = found[:1]
        return code

    def cancel(self) -> None:
        self._cancel.set()
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ------------------------------------------------------------- 读管道
    def _read_stdout(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if not line.startswith("{"):
                self._log(line)
                continue
            try:
                event = json.loads(line)
            except ValueError:
                self._log(line)
                continue
            self._dispatch(event)
        proc.stdout.close()

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").replace("\r", "").rstrip()
            if not line.strip():
                continue
            with self._lock:
                self._tail.append(line)
            self._log(line)
        proc.stderr.close()

    def _dispatch(self, event: dict) -> None:
        kind = event.get("event")
        if kind == "done":
            with self._lock:
                self.outputs = [Path(p) for p in event.get("outputs") or []]
                self.page_count = int(event.get("page_count") or 0)
            if self.on_event:
                self.on_event(event)
        elif kind == "error":
            message = str(event.get("message") or "转换失败")
            with self._lock:
                self.error = message
            if self.on_event:
                self.on_event(event)
        elif kind in ("progress", "status", "log"):
            if kind == "log":
                self._log(str(event.get("line", "")))
            elif self.on_event:
                self.on_event(event)

    def _log(self, line: str) -> None:
        if self.on_log and line.strip():
            self.on_log(line.rstrip())
