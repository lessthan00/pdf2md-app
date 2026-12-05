#!/usr/bin/env python
"""PDF2MD 的转换 worker —— 在 marker 引擎环境里跑，一次进程转换一个文件。

协议：stdout 只写 JSON 行（一行一个事件），stderr 是人看的日志。
事件类型：
    {"event": "status",   "message": str}
    {"event": "progress", "desc": str, "n": int, "total": int}
    {"event": "log",      "line": str}
    {"event": "done",     "outputs": [str], "page_count": int, "elapsed": float}
    {"event": "error",    "message": str}

为什么自己抓 tqdm：marker 的版面/识别阶段进度条只走 stderr，Hugging Face 的
模型下载也一样。这里用一层 stderr 代理把它解析成 progress 事件，界面就能显示
"下载模型 45%" 这种真实进度，而不是干等。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------- 协议输出
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):  # pragma: no cover
    pass
_EMIT_STREAM = sys.stdout
_REAL_STDERR = sys.stderr


def emit(event: str, **fields) -> None:
    payload = {"event": event}
    payload.update(fields)
    try:
        _EMIT_STREAM.write(json.dumps(payload, ensure_ascii=False) + "\n")
        _EMIT_STREAM.flush()
    except (BrokenPipeError, ValueError):  # 父进程没了就安静退出
        pass


def log_line(text: str) -> None:
    if text.strip():
        emit("log", line=text)


# ---------------------------------------------------------------- tqdm 代理
_TQDM_RE = re.compile(
    r"^\s*(?P<desc>[^:|]{0,70}?)\s*:\s*(?P<pct>\d{1,3})%\|[^|]*\|\s*"
    r"(?P<num>[\d.,]+\s*[A-Za-z]*)\s*/\s*(?P<den>[\d.,]+\s*[A-Za-z]*)"
)
_BARE_TQDM_RE = re.compile(r"^\s*(?P<pct>\d{1,3})%\|[^|]*\|")

_DESC_ZH = {
    "fetching": "下载模型",
    "downloading": "下载模型",
    "download": "下载模型",
    "processing documents": "处理文档",
    "layout": "版面分析",
    "layout detection": "版面分析",
    "detect": "版面分析",
    "ocr": "识别文字",
    "recognition": "识别文字",
    "text recognition": "识别文字",
    "table": "处理表格",
    "table recognition": "处理表格",
    "equation": "处理公式",
    "math": "处理公式",
    "reading order": "分析阅读顺序",
}


def _zh(desc: str) -> str:
    key = (desc or "").strip().lower()
    if key in _DESC_ZH:
        return _DESC_ZH[key]
    for token, value in _DESC_ZH.items():
        if token and token in key:
            return value
    return "处理中" if not desc else desc.strip()[:24]


def _to_number(raw: str) -> float | None:
    text = raw.strip().replace(",", "")
    match = re.match(r"^([\d.]+)\s*([KMGT]?)$", text, re.I)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    scale = {"": 1, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}
    return value * scale.get(match.group(2).upper(), 1)


class StderrProxy(io.TextIOBase):
    """把 stderr 里的 tqdm 进度解析成事件，其余内容原样转给真正的 stderr。"""

    def __init__(self, real: io.TextIOBase) -> None:
        self._real = real
        self._buffer = ""
        self._last: dict[str, tuple] = {}

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return "utf-8"

    def isatty(self) -> bool:
        return True

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        if self._buffer:
            self._emit_line(self._buffer)
            self._buffer = ""
        try:
            self._real.flush()
        except (OSError, ValueError):
            pass

    def write(self, text: str) -> int:  # type: ignore[override]
        if not text:
            return 0
        self._buffer += text
        while True:
            match = re.search(r"[\r\n]", self._buffer)
            if not match:
                break
            line = self._buffer[: match.start()]
            self._buffer = self._buffer[match.end():]
            self._emit_line(line)
        return len(text)

    def _emit_line(self, line: str) -> None:
        stripped = line.strip()
        if not stripped:
            return
        match = _TQDM_RE.match(stripped)
        if match:
            desc = _zh(match.group("desc"))
            num, den = _to_number(match.group("num")), _to_number(match.group("den"))
            if num is not None and den and den > 0 and den < 100000:
                key = (int(num), int(den))
                if self._last.get(desc) != key:
                    self._last[desc] = key
                    emit("progress", desc=desc, n=key[0], total=key[1])
                return
            pct = int(match.group("pct"))
            if self._last.get(desc) != pct:
                self._last[desc] = pct
                emit("progress", desc=desc, n=pct, total=100)
            return
        bare = _BARE_TQDM_RE.match(stripped)
        if bare:
            pct = int(bare.group("pct"))
            desc = "处理中"
            if self._last.get(desc) != pct:
                self._last[desc] = pct
                emit("progress", desc=desc, n=pct, total=100)
            return
        # 不是进度条：当普通日志
        try:
            self._real.write(line.rstrip() + "\n")
            self._real.flush()
        except (OSError, ValueError):
            pass


# ---------------------------------------------------------------- 进度包装
_NAMES = {
    "TextProcessor": "整理文字",
    "TableProcessor": "处理表格",
    "EquationProcessor": "处理公式",
    "ListProcessor": "整理列表",
    "SectionHeaderProcessor": "识别标题层级",
    "FootnoteProcessor": "处理脚注",
    "PageHeaderProcessor": "去页眉页脚",
    "IgnoreTextProcessor": "过滤干扰文字",
    "ReferenceProcessor": "整理引用",
    "BlockquoteProcessor": "处理引用块",
    "CodeProcessor": "处理代码块",
    "LineNumbersProcessor": "处理行号",
    "DocumentTOCProcessor": "处理目录",
    "LineMergeProcessor": "合并行",
    "BlockRelabelProcessor": "重标区块",
    "MarginaliaProcessor": "处理页边注",
    "BlankPageProcessor": "处理空白页",
    "DebugProcessor": "调试输出",
}


def _label(processor: object) -> str:
    name = type(processor).__name__
    if name in _NAMES:
        return _NAMES[name]
    return name.replace("Processor", "") or "处理"


class _Step:
    """把 marker 的 processor 包一层，跑之前报一次真实进度。"""

    __slots__ = ("_inner", "_index", "_total", "_desc")

    def __init__(self, inner, index: int, total: int) -> None:
        self._inner = inner
        self._index = index
        self._total = total
        self._desc = _label(inner)

    def __call__(self, document):
        emit("progress", desc=self._desc, n=self._index + 1, total=self._total)
        return self._inner(document)


# ---------------------------------------------------------------- 主流程
def _page_count(pdf_path: Path) -> int:
    try:
        import pypdfium2 as pdfium  # marker 依赖，顺手用

        document = pdfium.PdfDocument(str(pdf_path))
        try:
            return len(document)
        finally:
            document.close()
    except Exception:  # noqa: BLE001 - 数不出来不影响转换
        return 0


def _ensure_models() -> None:
    """fast / no_ocr 用的是 Indra ONNX 模型，缺了就在这一步下载（带进度）。"""
    emit("status", message="检查 OCR 模型（首次使用会联网下载）")
    try:
        import indra_ocr.models as indra_models

        path = indra_models.model_dir()
        log_line(f"Indra 模型：{path}")
    except Exception as exc:  # noqa: BLE001
        log_line(f"模型检查没成功（转换时还会再试一次）：{exc}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tail_text(path: Path, lines: int = 30) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def _start_local_server(llama: str, model: str, mmproj: str) -> tuple[subprocess.Popen, str]:
    """在 Windows 上自己起 llama-server（绕开 surya 的 POSIX spawn）。"""
    port = _free_port()
    alias = os.environ.get("SURYA_MODEL_CHECKPOINT", "datalab-to/surya-ocr-2.5")
    cmd = [
        llama, "-m", model, "--mmproj", mmproj,
        "-ngl", os.environ.get("LLAMA_CPP_NGL", "99"),
        "--host", "127.0.0.1", "--port", str(port),
        "--parallel", os.environ.get("SURYA_INFERENCE_PARALLEL", "2"),
        "--ctx-size", os.environ.get("SURYA_INFERENCE_CTX_SIZE", "16384"),
        "--alias", alias, "--jinja", "--special",
    ]
    log_path = Path(tempfile.gettempdir()) / f"pdf2md-llama-{os.getpid()}.log"
    log_fp = open(log_path, "wb")
    creationflags = 0x08000000 if os.name == "nt" else 0
    log_line(f"启动 llama-server（端口 {port}），日志：{log_path}")
    proc = subprocess.Popen(cmd, stdout=log_fp, stderr=subprocess.STDOUT,
                            creationflags=creationflags)
    deadline = time.time() + float(os.environ.get("PDF2MD_LLAMA_STARTUP_TIMEOUT", "600"))
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"llama-server 退出（码 {proc.returncode}）：\n{_tail_text(log_path)}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                if resp.status == 200:
                    log_line("llama-server 健康检查通过")
                    return proc, f"http://127.0.0.1:{port}/v1"
        except Exception:  # noqa: BLE001 - 还在加载
            pass
        time.sleep(1.5)
    proc.terminate()
    raise RuntimeError(f"llama-server 启动超时，日志：{log_path}")


def _stop_local_server(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def convert(source: Path, out_dir: Path, args: argparse.Namespace) -> int:
    started = time.time()
    total_pages = _page_count(source)
    if total_pages:
        emit("status", message=f"PDF 共 {total_pages} 页")

    pages: list[int] = []
    if args.pages:
        pages = [int(p) for p in args.pages.split(",") if p.strip()]

    mode = args.mode
    if mode not in ("no_ocr", "fast", "indra", "balanced", "vllm", "surya", "accurate"):
        mode = "fast"

    load_indra = mode not in ("vllm", "surya", "accurate")
    no_server = mode in ("no_ocr", "fast", "indra")
    external_server = os.environ.get("SURYA_INFERENCE_URL", "").strip()
    _server_proc = None
    if mode in ("balanced", "vllm", "surya", "accurate"):
        llama = _find_llama_server()
        if llama:
            # surya 在 import 时就把这些设置固化下来，必须赶在 import marker 之前写。
            os.environ.setdefault("LLAMA_CPP_BINARY", llama)
            os.environ.setdefault("SURYA_INFERENCE_BACKEND", "llamacpp")
            os.environ.setdefault("SURYA_INFERENCE_PARALLEL", "2")
            log_line(f"llama-server：{llama}（Surya 后端：llamacpp）")
            local_model = os.environ.get("SURYA_GGUF_LOCAL_MODEL_PATH", "").strip()
            local_mmproj = os.environ.get("SURYA_GGUF_LOCAL_MMPROJ_PATH", "").strip()
            if local_model:
                log_line(f"模型：{local_model}")
            # Windows 上不能让 surya 自己 spawn：它的 spawn.py 用 os.waitpid/os.WNOHANG，
            # Windows 没有（AttributeError 后降级）。这里我们自己起服务，让它走外部 URL。
            if os.name == "nt" and not external_server:
                if local_model and local_mmproj:
                    _server_proc, url = _start_local_server(llama, local_model, local_mmproj)
                    os.environ["SURYA_INFERENCE_URL"] = url
                    log_line(f"llama-server 已启动：{url}")
                else:
                    raise RuntimeError(
                        "均衡/精准模式需要本地模型：请在“引擎设置”点“一键安装（约 1.4 GB）”，"
                        "或设置 SURYA_INFERENCE_URL 指向已有的推理服务")
        elif external_server:
            log_line(f"使用外部推理服务：{external_server}")
        else:
            log_line("提示：精准/均衡模式需要 llama-server，当前环境没找到；"
                     "如果转换失败，改用“快速”或“无 OCR”模式。")
            log_line("  配法：“引擎设置”里点“一键安装”，或填 llama-server.exe 的路径。")

    try:
        _ensure_models()

        emit("status", message="加载 marker 引擎")
        from marker.config.parser import ConfigParser
        from marker.models import create_model_dict
        from marker.output import save_output

        kwargs: dict = {
            "mode": mode,
            "output_format": "markdown",
            "output_dir": str(out_dir),
        }
        if pages:
            kwargs["page_range"] = ",".join(str(p) for p in pages)
        if args.no_images:
            kwargs["disable_image_extraction"] = True
        if args.keep_headers:
            kwargs["keep_headers_footers"] = True

        config_parser = ConfigParser(kwargs)
        config = config_parser.generate_config_dict()

        artifacts = create_model_dict(load_indra=load_indra, no_server=no_server)
        emit("status", message="模型已就绪，开始解析页面")

        converter_cls = config_parser.get_converter_cls()
        converter = converter_cls(
            config=config,
            artifact_dict=artifacts,
            processor_list=config_parser.get_processors(),
            renderer=config_parser.get_renderer(),
            llm_service=config_parser.get_llm_service(),
        )

        steps = list(getattr(converter, "processor_list", []) or [])
        # LLM 系列处理器在没开 use_llm 时是空转，不给它们占进度条
        tickable = [processor for processor in steps if not type(processor).__name__.startswith("LLM")]
        total_steps = len(tickable) + 1
        if steps:
            wrapped, index = [], 0
            for processor in steps:
                if type(processor).__name__.startswith("LLM"):
                    wrapped.append(processor)
                else:
                    wrapped.append(_Step(processor, index, total_steps))
                    index += 1
            converter.processor_list = wrapped

        out_dir.mkdir(parents=True, exist_ok=True)
        rendered = converter(str(source))
        emit("progress", desc="生成 Markdown", n=total_steps, total=total_steps)

        stem = source.stem
        save_output(rendered, str(out_dir), stem)

        outputs = [out_dir / f"{stem}.{ext}" for ext in ("md", "html", "json")]
        outputs = [str(p) for p in outputs if p.exists()]
        if not outputs:
            outputs = [str(p) for p in sorted(out_dir.glob("*.md"))]

        elapsed = round(time.time() - started, 1)
        log_line(f"完成：{stem}（{elapsed}s）")
        emit(
            "done",
            outputs=outputs,
            page_count=int(getattr(converter, "page_count", 0) or total_pages or 0),
            elapsed=elapsed,
        )
        return 0


    finally:
        _stop_local_server(_server_proc)

def _find_llama_server() -> str | None:
    """定位 llama-server：环境变量 → PATH → 本机常见位置。

    GUI 会把自己找到的路径写进 LLAMA_CPP_BINARY 传进来，所以这里先看环境变量；
    用户直接跑 worker 时也能用 PDF2MD_LLAMA_SERVER 指定。
    """
    import shutil

    for name in ("PDF2MD_LLAMA_SERVER", "LLAMA_CPP_BINARY"):
        value = os.environ.get(name)
        if value and Path(value).expanduser().is_file():
            return str(Path(value).expanduser())
    for name in ("llama-server", "llama-server.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def check_engine() -> int:
    """--check：只验证引擎能起来，不转换。"""
    try:
        import importlib.metadata as metadata

        import marker  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        emit("log", line=f"导入 marker 失败：{exc}")
        emit("error", message=f"这个解释器里没有可用的 marker：{exc}")
        return 2
    try:
        version = metadata.version("marker-pdf")
    except Exception:  # noqa: BLE001
        version = "unknown"
    emit("status", message=f"marker-pdf {version} 可用")
    emit("done", outputs=[], page_count=0, elapsed=0.0)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PDF2MD marker worker")
    parser.add_argument("--source", help="要转换的 PDF")
    parser.add_argument("--out-dir", help="输出目录（已存在）")
    parser.add_argument("--mode", default="fast", help="fast / no_ocr / balanced")
    parser.add_argument("--pages", default="", help="逗号分隔的 0 基页码")
    parser.add_argument("--no-images", action="store_true", help="不提取图片")
    parser.add_argument("--keep-headers", action="store_true", help="保留页眉页脚")
    parser.add_argument("--check", action="store_true", help="只检查引擎")
    args = parser.parse_args(argv)

    # 之后所有 print 都进 stderr，stdout 留给协议
    sys.stdout = sys.stderr
    sys.stderr = StderrProxy(_REAL_STDERR)

    if args.check:
        return check_engine()

    if not args.source or not args.out_dir:
        emit("error", message="缺少 --source 或 --out-dir")
        return 2

    source = Path(args.source).expanduser()
    out_dir = Path(args.out_dir).expanduser()
    if not source.is_file():
        emit("error", message=f"文件不存在：{source}")
        return 2

    try:
        return convert(source, out_dir, args)
    except KeyboardInterrupt:  # pragma: no cover
        emit("error", message="已取消")
        return 130
    except Exception as exc:  # noqa: BLE001 - 边界必须兜住，界面才知道发生了什么
        detail = traceback.format_exc()
        for line in detail.strip().splitlines()[-6:]:
            log_line(line)
        message = f"{type(exc).__name__}: {exc}"
        emit("error", message=message.strip()[:500] or "转换失败")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
