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
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import APP_ROOT
from .settings import data_dir, load_settings, surya_model_files

EventCallback = Callable[[dict], None]
LogCallback = Callable[[str], None]

PYTHON_ENV_FLAGS = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

#: surya 用这个环境变量定位 llama-server（见 surya/settings.py 的 LLAMA_CPP_BINARY）。
LLAMA_ENV_VAR = "LLAMA_CPP_BINARY"
#: surya 的推理后端。不显式指定时它按“有 NVIDIA 显卡 → vllm（靠 docker/podman 起容器）”，
#: 没装/没启动容器就直接失败，marker 再降级成 Indra 全页 OCR。找到 llama-server 时钉成 llamacpp。
BACKEND_ENV_VAR = "SURYA_INFERENCE_BACKEND"
#: 本程序自己认的两个指向 llama-server 的环境变量（优先级高于 PATH）。
LLAMA_ENV_HINTS = ("PDF2MD_LLAMA_SERVER", LLAMA_ENV_VAR)
LLAMA_BINARIES = ("llama-server.exe", "llama-server")
#: 这些模式走 Surya VLM，需要 llama-server。
VLM_MODES = frozenset({"balanced", "vllm", "surya", "accurate"})


def _no_window() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}


def mode_needs_llama(mode: str) -> bool:
    """这个转换模式要不要 llama-server（均衡/精准要，快速/无 OCR 不要）。"""
    return (mode or "").lower() in VLM_MODES


def _pick_llama(raw: str | Path | None) -> Path | None:
    """把用户填的路径/目录解析成 llama-server 可执行文件；解析不了返回 None。"""
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if candidate.is_dir():
        for name in LLAMA_BINARIES:
            if (candidate / name).is_file():
                return candidate / name
        return None
    return candidate if candidate.is_file() else None


def resolve_llama_path(raw: str | Path) -> Path | None:
    """只校验用户填的这一条，不回落环境变量/PATH（界面“检测”用）。"""
    return _pick_llama(raw)


def find_llama_server(configured: str | Path | None = None) -> Path | None:
    """找 llama-server 可执行文件；找不到返回 None。

    只有均衡/精准模式才用得到。顺序和引擎解释器那套保持一致：
    设置里的路径 → 环境变量 → PATH → 本程序数据目录 → llama.cpp 常见构建目录。
    传目录也认：会去里面找 llama-server.exe。
    """
    for raw in (
        configured,
        *(os.environ.get(name) for name in LLAMA_ENV_HINTS),
    ):
        found = _pick_llama(raw)
        if found:
            return found
    for name in LLAMA_BINARIES:
        which = shutil.which(name)
        if which:
            return Path(which)
    for candidate in (
        data_dir() / "bin" / "llama-server.exe",
        Path.home() / "llama.cpp" / "build" / "bin" / "llama-server.exe",
        Path.home() / "llama.cpp" / "llama-server.exe",
        Path.home() / ".cache" / "llama.cpp" / "llama-server.exe",
    ):
        if candidate.is_file():
            return candidate
    return None


def configured_llama_server(settings: dict | None = None) -> Path | None:
    """按当前设置和环境找 llama-server（给界面和引擎子进程共用）。"""
    configured = ""
    if settings is None:
        try:
            configured = load_settings().get("llama_server", "")
        except Exception:  # noqa: BLE001 - 设置读坏了不能拦住转换
            configured = ""
    else:
        configured = settings.get("llama_server", "") or ""
    return find_llama_server(configured)


def engine_env(llama_server: str | Path | None = None) -> dict:
    """给引擎子进程的环境：UTF-8、不抢线程、不打乱用户缓存位置。

    找到 llama-server 时顺手写进 ``LLAMA_CPP_BINARY``（surya 认这个），
    这样均衡/精准模式不用用户自己去设环境变量。
    """
    env = dict(os.environ)
    env.update(PYTHON_ENV_FLAGS)
    env["TOKENIZERS_PARALLELISM"] = "false"
    env["GRPC_VERBOSITY"] = "ERROR"
    env["GLOG_minloglevel"] = "2"
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    binary = find_llama_server(llama_server) if llama_server else configured_llama_server()
    if binary:
        env[LLAMA_ENV_VAR] = str(binary)
        # 关键：NVIDIA 机器上 surya 默认选 vllm（podman/docker），没容器就会失败降级。
        # 用户显式设了后端就尊重用户，否则钉成 llamacpp。
        env.setdefault(BACKEND_ENV_VAR, "llamacpp")
        # 下好模型就直接指给 surya，免得它再走 Hugging Face（国内经常连不上）。
        models = surya_model_files()
        if models:
            env.setdefault("SURYA_GGUF_LOCAL_MODEL_PATH", str(models[0]))
            env.setdefault("SURYA_GGUF_LOCAL_MMPROJ_PATH", str(models[1]))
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


def _candidates(preferred: str | Path | None,
                engine_path: str | Path | None = None) -> Iterable[tuple[Path, str]]:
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
        pick(engine_path, "设置里的引擎目录"),
        pick(data_dir() / "engine", "本程序自动安装的引擎"),
        pick(Path.home() / "marker-env", "用户目录 marker-env"),
        pick(sys.executable, "当前解释器"),
        pick(shutil.which("python"), "PATH 里的 python"),
        pick(shutil.which("python3"), "PATH 里的 python3"),
    ))


def discover_engine(preferred: str | Path | None = None,
                    engine_path: str | Path | None = None) -> Engine | None:
    """按优先级找引擎：指定路径 → 引擎目录 → 自动安装的 → marker-env → 当前/PATH。"""
    for path, source in _candidates(preferred, engine_path):
        version = probe_version(path)
        if version:
            return Engine(python=path, source=source, version=version)
    return None


def uv_path() -> str | None:
    """本机可用的 uv（自动下载逻辑在 bootstrap 里，这里只查已有）。"""
    from .bootstrap import find_uv

    found = find_uv()
    return str(found) if found else None


def install_engine(target: Path, on_log: LogCallback | None = None,
                   on_progress=None, python: str | None = None,
                   fresh: bool = False) -> bool:
    """准备 marker 环境：uv → Python（没有就装）→ venv → marker-pdf。

    委托给 bootstrap，那里处理断点、多来源下载、失败分类和国内镜像。
    """
    from .bootstrap import install_engine as _install

    return _install(Path(target), on_log=on_log, on_progress=on_progress,
                    python=python, fresh=fresh)


MIN_SUPPORTED_VERSION = (2, 0)


def smoke_engine(engine: Engine) -> tuple[bool, str]:
    """拽一下真环境：import marker（不只查元数据），顺便报版本兼容性。

    返回值：(能用吗, 说明)。发现旧版引擎时说明里带提示。
    """
    code = (
        "import importlib.metadata as m;"
        "import marker, marker.converters.pdf;"
        "print(m.version('marker-pdf'))"
    )
    try:
        result = subprocess.run(
            [str(engine.python), "-c", code], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, env=engine_env(),
            **_no_window(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"启动失败：{exc}"
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        return False, (tail[-1][:200] if tail else f"退出码 {result.returncode}")
    version = (result.stdout or "").strip().splitlines()
    version_text = version[-1].strip() if version else ""
    parts = tuple(int("".join(ch for ch in chunk if ch.isdigit()) or 0)
                  for chunk in version_text.split(".")[:2])
    if parts and parts < MIN_SUPPORTED_VERSION:
        return True, f"marker {version_text} 偏旧（需要 2.x），建议在“引擎设置”里重建"
    return True, f"marker {version_text} 可用"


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
        llama_server: str | Path | None = None,
        on_event: EventCallback | None = None,
        on_log: LogCallback | None = None,
    ) -> None:
        self.engine = engine
        self.source = Path(source).expanduser().resolve()
        self.out_root = Path(out_root).expanduser().resolve()
        self.out_dir = self.out_root / self.source.stem
        self.mode = mode
        self.pages = list(pages or [])
        self.llama_server = llama_server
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
                stdin=subprocess.DEVNULL, env=engine_env(self.llama_server),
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
