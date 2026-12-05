"""一键安装 llama-server（均衡/精准模式才用得到）。

为什么单独一个模块：引擎（marker）走 uv + PyPI；llama-server 在 GitHub
release 里，是一个 20 多 MB 的 zip，解压出 exe 和一堆 dll 才能跑。
界面点一下，这里负责：查最新 release → 下载（带 GitHub 镜像回退）→ 解压
→ 试跑 `llama-server --version` → 放到位。失败一律返回 None 并写日志，
不抛给界面。
"""

from __future__ import annotations

import io
import http.client
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from .engine import CREATE_NO_WINDOW, find_llama_server
from .settings import llama_dir, model_dir

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[str, int, int], None]

#: 只认“Windows x64 + CPU”这一种包：不挑显卡，哪台机器都能跑。
ASSET_PATTERN = re.compile(r"^llama-.*-bin-win-cpu-x64\.zip$", re.IGNORECASE)
API_URL = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15"
#: 国内直连 GitHub 经常慢/断；按顺序换镜像（空串 = 官方）。
MIRRORS = ("", "https://ghfast.top/", "https://gh-proxy.com/")
#: 完整 CPU 包约 24 MB，明显偏小说明下到了错误页/被拦截。
MIN_ZIP_BYTES = 8 * 1024 * 1024
#: 解压 + dll 加起来不到 100 MB，留 200 MB 足够。
DISK_NEED_BYTES = 200 * 1024 * 1024
USER_AGENT = "PDF2MD/2.1.3 (+https://github.com/ggml-org/llama.cpp)"
CHUNK = 64 * 1024

_open = urllib.request.urlopen  # 测试里替换这一个


class LlamaError(RuntimeError):
    """下载/解压/校验失败（消息直接进日志）。"""


def _deadline(callback: Callable[[], object], seconds: float, label: str):
    """给一次网络请求加硬超时。

    socket 的 timeout 管不住 DNS 解析和 TLS 握手前卡住的情况（公司网络/代理
    里很常见），这里再套一层线程 join，超时就当这次来源失败，换下一个。
    """
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["value"] = callback()
        except BaseException as exc:  # noqa: BLE001 - 转交给调用方
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise LlamaError(f"{label}超时（{seconds:.0f} 秒）")
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box["value"]


def _noop_log(_text: str) -> None:
    pass


def _noop_progress(_stage: str, _pct: int, _total: int) -> None:
    pass


def _request(url: str, timeout: float) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT})


def _fetch_releases(url: str) -> list:
    with _open(_request(url, 30), timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def _api_assets(log: LogCallback) -> dict:
    """取最新一个带 CPU x64 包的 release（llama.cpp 现在把二进制放 nightly 里）。"""
    last: Exception | None = None
    for prefix in MIRRORS:
        url = prefix + API_URL
        try:
            releases = _deadline(lambda url=url: _fetch_releases(url), 45, "查询 release")
        except (urllib.error.URLError, OSError, ValueError, LlamaError,
                http.client.HTTPException) as exc:
            last = exc
            log(f"查询 release 失败（{prefix or 'GitHub'}）：{exc}")
            continue
        for release in releases if isinstance(releases, list) else []:
            if release.get("draft"):
                continue
            for asset in release.get("assets") or []:
                if ASSET_PATTERN.match(asset.get("name", "")):
                    return {
                        "tag": str(release.get("tag_name") or "unknown"),
                        "name": asset["name"],
                        "url": asset["browser_download_url"],
                        "size": int(asset.get("size") or 0),
                        # 哪个来源查到了，下载就优先用它（大概率也能下）
                        "prefix": prefix,
                    }
        log(f"这个 release 列表里没有 CPU x64 包（{prefix or 'GitHub'}）")
    raise LlamaError(f"没找到 llama.cpp 的 Windows CPU 包：{last or 'release 里没有'}") from last


def _download(url: str, total: int, log: LogCallback,
              progress: ProgressCallback) -> bytes:
    chunks: list[bytes] = []
    got = 0
    started = time.monotonic()
    # 读 30 秒还没数据就当这个来源卡死（DNS/TLS 卡住时 socket 超时也生效）
    with _open(_request(url, 30), timeout=30) as response:
        if total <= 0:
            total = int(response.headers.get("Content-Length") or 0)
        while True:
            chunk = response.read(CHUNK)
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
            if total:
                progress("下载 llama-server", int(got * 100 / total), 100)
                # 90 秒内连 1/4 都不到说明这条路太慢，换镜像
                if time.monotonic() - started > 90 and got < total * 0.25:
                    speed = got / max(time.monotonic() - started, 1) / 1024
                    raise LlamaError(f"下载太慢（{speed:.0f} KB/s），换下一个来源")
    data = b"".join(chunks)
    log(f"下载完成：{len(data) / 1024 / 1024:.1f} MB")
    if len(data) < MIN_ZIP_BYTES:
        raise LlamaError(f"包太小（{len(data)} 字节），可能被代理/防火墙拦了")
    return data


def _extract(data: bytes, staging: Path, progress: ProgressCallback) -> Path:
    """把 zip 里的 exe/dll 解到 staging（llama-server.exe 依赖同目录的一堆 dll）。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise LlamaError("下载到的不是 zip（可能被门户/代理替换了）") from exc
    with archive:
        bad = archive.testzip()
        if bad:
            raise LlamaError(f"zip 校验失败：{bad}")
        members = [m for m in archive.infolist()
                   if not m.is_dir() and m.filename.lower().endswith((".exe", ".dll"))]
        names = {Path(m.filename.replace("\\", "/")).name for m in members}
        if "llama-server.exe" not in names:
            raise LlamaError("zip 里没有 llama-server.exe（包结构变了）")
        staging.mkdir(parents=True, exist_ok=True)
        total = len(members)
        for index, member in enumerate(members, start=1):
            # 扁平解压 + 只取文件名，顺手挡掉 ../ 之类的路径穿越
            name = Path(member.filename.replace("\\", "/")).name
            if not name:
                continue
            with archive.open(member) as src, open(staging / name, "wb") as dst:
                shutil.copyfileobj(src, dst)
            progress("解压 llama-server", index, total)
    return staging / "llama-server.exe"


def probe_llama_server(exe: Path | str, timeout: float = 60) -> str | None:
    """跑一下 `llama-server --version`，能跑起来就返回版本串。"""
    try:
        result = subprocess.run(
            [str(exe), "--version"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    text = f"{result.stdout or ''}{result.stderr or ''}".strip()
    if result.returncode != 0 or not text:
        return None
    match = re.search(r"version:\s*(\S+)", text) or re.search(r"build\s+(\d+)", text)
    return match.group(1) if match else text.splitlines()[0][:40]


def _install_into(staging: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for item in staging.iterdir():
        if item.is_file():
            shutil.move(str(item), str(target / item.name))


def install_llama_server(target: Path | None = None,
                         on_log: LogCallback | None = None,
                         on_progress: ProgressCallback | None = None) -> Path | None:
    """下载并安装 llama-server；成功返回 exe 路径，失败返回 None。

    装到 ``<数据目录>/bin``，和引擎发现链里的位置一致；已有一份能跑的就不重下。
    """
    log = on_log or _noop_log
    progress = on_progress or _noop_progress
    destination = Path(target) if target else llama_dir()

    present = destination / "llama-server.exe"
    if present.is_file():
        version = probe_llama_server(present)
        if version:
            log(f"已经有可用的 llama-server（{version}）：{present}")
            return present
    # 用户自己装过（比如 CUDA 版）就用他那份，别再下一份 CPU 版
    existing = find_llama_server()
    if existing and probe_llama_server(existing):
        log(f"使用已有的 llama-server：{existing}")
        return existing

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"目录不可写：{destination.parent}（{exc}）")
        return None
    try:
        free = shutil.disk_usage(destination.parent).free
    except OSError:
        free = DISK_NEED_BYTES
    if free < DISK_NEED_BYTES:
        log(f"磁盘不够：需要约 200 MB，只剩 {free / 1024 / 1024:.0f} MB")
        return None

    log("查询 llama.cpp 最新 release")
    try:
        asset = _api_assets(log)
    except LlamaError as exc:
        log(str(exc))
        return None
    log(f"找到 {asset['name']}（{asset['size'] / 1024 / 1024:.1f} MB，{asset['tag']}）")

    # 不要用 tempfile.mkdtemp：它按 0o700 建目录，在开了“受控文件夹访问”/
    # 受限沙箱的机器上会建出连自己都写不进去的目录。
    staging = destination.parent / f"llama-staging-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        staging.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"建不了临时目录：{staging}（{exc}）")
        return None
    prefixes = [asset["prefix"]] + [m for m in MIRRORS if m != asset["prefix"]]
    try:
        for prefix in prefixes:
            url = prefix + asset["url"]
            try:
                log(f"下载来源：{prefix or 'GitHub'}")
                data = _deadline(
                    lambda url=url: _download(url, asset["size"], log, progress),
                    300, "下载 llama-server")
                exe = _extract(data, staging, progress)
                version = probe_llama_server(exe)
                if not version:
                    raise LlamaError("下载解压完成，但 llama-server 起不来（可能缺 VC++ 运行库）")
                _install_into(staging, destination)
                (destination / ".llama-version").write_text(
                    f"{asset['tag']} {version}\n", encoding="utf-8")
                log(f"llama-server 就绪（{version}）：{destination / 'llama-server.exe'}")
                return destination / "llama-server.exe"
            except (LlamaError, urllib.error.URLError, OSError,
                    zipfile.BadZipFile, http.client.HTTPException) as exc:
                log(f"这个来源不行（{prefix or 'GitHub'}）：{exc}")
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                    staging.mkdir(parents=True, exist_ok=True)
        return None
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def installed_llama_version() -> str | None:
    """读安装标记（`--llama-check` 用来显示装的是哪个 build）。"""
    marker = llama_dir() / ".llama-version"
    try:
        return marker.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# ---------------------------------------------------------------- Surya 模型
#: 均衡/精准模式要的 GGUF（surya 自己的默认仓库）。
MODEL_REPO = "datalab-to/surya-ocr-2.5-gguf"
MODEL_FILES = ("surya-2.5.gguf", "surya-2.5-mmproj.gguf")
#: 多个下载源：先试能连上的，再按顺序回落。国内 HF 常被墙，hf-mirror 一般能通。
MODEL_BASES = ("https://huggingface.co", "https://hf-mirror.com")
DISK_MODEL_BYTES = 2 * 1024 * 1024 * 1024
MODEL_SIZE_HINT = "约 1.4 GB"


def default_min_model_bytes() -> dict[str, int]:
    return {
        MODEL_FILES[0]: 300 * 1024 * 1024,   # 实际约 1.13 GB
        MODEL_FILES[1]: 50 * 1024 * 1024,    # 实际约 198 MB
    }


MIN_MODEL_BYTES = default_min_model_bytes()


def _gguf_ok(path: Path, minimum: int) -> bool:
    try:
        if path.stat().st_size < minimum:
            return False
        with open(path, "rb") as handle:
            return handle.read(4) == b"GGUF"
    except OSError:
        return False


def surya_model_paths(base: Path | None = None) -> tuple[Path, Path] | None:
    """模型下齐了吗（界面/引擎/worker 共用）。"""
    folder = Path(base) if base else model_dir()
    model = folder / MODEL_FILES[0]
    mmproj = folder / MODEL_FILES[1]
    if _gguf_ok(model, MIN_MODEL_BYTES[MODEL_FILES[0]]) and \
            _gguf_ok(mmproj, MIN_MODEL_BYTES[MODEL_FILES[1]]):
        return model, mmproj
    return None


def _model_bases(log: LogCallback) -> list[str]:
    """哪个源能连上就用它开头，其余按原顺序兜底。"""
    for base in MODEL_BASES:
        url = f"{base}/api/models/{MODEL_REPO}"
        try:
            _deadline(lambda url=url: _fetch_releases(url), 20, "探测模型源")
        except (urllib.error.URLError, OSError, ValueError, LlamaError,
                http.client.HTTPException) as exc:
            log(f"模型源连不上（{base.split('//')[-1]}）：{exc}")
            continue
        return [base] + [item for item in MODEL_BASES if item != base]
    return list(MODEL_BASES)


def _download_model_file(base: str, name: str, part: Path, log: LogCallback,
                         progress: ProgressCallback) -> int:
    """带断点续传的下载（1.1 GB 重下太亏）。"""
    start = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": USER_AGENT}
    if start:
        headers["Range"] = f"bytes={start}-"
    url = f"{base}/{MODEL_REPO}/resolve/main/{name}?download=true"
    with _open(urllib.request.Request(url, headers=headers), timeout=30) as response:
        status = int(getattr(response, "status", 200) or 200)
        if start and status != 206:  # 服务端不认 Range：从头来
            start = 0
            part.unlink(missing_ok=True)
        total = start + int(response.headers.get("Content-Length") or 0)
        got = start
        started = time.monotonic()
        with open(part, "ab" if start else "wb") as handle:
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                got += len(chunk)
                if total:
                    progress(f"下载模型 {name}", int(got * 100 / total), 100)
                    remaining = total - start
                    if remaining > 0 and time.monotonic() - started > 120 \
                            and got - start < remaining * 0.02:
                        speed = (got - start) / (time.monotonic() - started) / 1024
                        raise LlamaError(f"下载太慢（{speed:.0f} KB/s），换下一个源")
    return got


def install_surya_model(target: Path | None = None,
                        on_log: LogCallback | None = None,
                        on_progress: ProgressCallback | None = None) -> tuple[Path, Path] | None:
    """下载 surya VLM 的 GGUF（模型 + mmproj），成功返回两个路径。"""
    log = on_log or _noop_log
    progress = on_progress or _noop_progress
    folder = Path(target) if target else model_dir()

    ready = surya_model_paths(folder)
    if ready:
        log(f"模型已存在：{ready[0].name} + {ready[1].name}")
        return ready

    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"模型目录不可写：{folder}（{exc}）")
        return None
    try:
        free = shutil.disk_usage(folder).free
        if free < DISK_MODEL_BYTES:
            log(f"磁盘不够：模型要 {MODEL_SIZE_HINT}，只剩 {free / 1024 ** 3:.1f} GB")
            return None
    except OSError:
        pass

    log(f"下载 Surya 模型（{MODEL_SIZE_HINT}）")
    bases = _model_bases(log)
    for name in MODEL_FILES:
        destination = folder / name
        if _gguf_ok(destination, MIN_MODEL_BYTES[name]):
            continue
        part = folder / f"{name}.part"
        done = False
        for base in bases:
            try:
                log(f"下载 {name}（{base.split('//')[-1]}）")
                _deadline(
                    lambda base=base: _download_model_file(base, name, part, log, progress),
                    3600, f"下载 {name}")
                if not _gguf_ok(part, MIN_MODEL_BYTES[name]):
                    raise LlamaError("文件校验失败（不是 GGUF 或太小）")
                if destination.exists():
                    destination.unlink()
                part.replace(destination)
                log(f"{name} 完成（{destination.stat().st_size / 1024 ** 3:.2f} GB）")
                done = True
                break
            except (urllib.error.URLError, OSError, ValueError, LlamaError,
                    http.client.HTTPException) as exc:
                log(f"这个源不行（{base.split('//')[-1]}）：{exc}")
        if not done:
            return None

    return surya_model_paths(folder)


def install_balanced_stack(target: Path | None = None, model_target: Path | None = None,
                           on_log: LogCallback | None = None,
                           on_progress: ProgressCallback | None = None) -> tuple[Path | None, bool]:
    """一键装齐均衡模式要的东西：llama-server + Surya 模型。

    返回 (llama-server 路径或 None, 模型是否就绪)。
    """
    exe = install_llama_server(target, on_log, on_progress)
    if not exe:
        return None, False
    return exe, install_surya_model(model_target, on_log, on_progress) is not None
