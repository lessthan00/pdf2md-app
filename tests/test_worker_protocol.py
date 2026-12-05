"""worker 协议的单元测试：tqdm 解析、中文映射、事件格式。

worker 是独立脚本（不在包里），这里按路径加载来测它的纯函数。
"""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKER_PATH = ROOT / "worker" / "marker_worker.py"


@pytest.fixture(scope="module")
def worker():
    spec = importlib.util.spec_from_file_location("marker_worker", WORKER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module._EMIT_STREAM = io.StringIO()
    return module


def events(worker) -> list[dict]:
    worker._EMIT_STREAM.seek(0)
    return [json.loads(line) for line in worker._EMIT_STREAM.read().splitlines() if line]


def test_emit_is_one_json_per_line(worker):
    worker._EMIT_STREAM = io.StringIO()
    worker.emit("status", message="你好")
    worker.emit("progress", desc="版面分析", n=1, total=3)
    payloads = events(worker)
    assert payloads[0] == {"event": "status", "message": "你好"}
    assert payloads[1]["event"] == "progress"


def test_stderr_proxy_parses_count_progress(worker):
    worker._EMIT_STREAM = io.StringIO()
    real = io.StringIO()
    proxy = worker.StderrProxy(real)
    proxy.write("\rLayout:  50%|#####     | 5/10 [00:01<00:01,  4.5it/s]")
    proxy.flush()
    payloads = events(worker)
    assert payloads == [{"event": "progress", "desc": "版面分析", "n": 5, "total": 10}]
    assert real.getvalue() == ""


def test_stderr_proxy_parses_byte_progress_as_percent(worker):
    worker._EMIT_STREAM = io.StringIO()
    proxy = worker.StderrProxy(io.StringIO())
    proxy.write("\rDownloading (incomplete total...):  45%|####   | 45.2M/110M [00:03<00:05]")
    proxy.flush()
    payloads = events(worker)
    assert payloads[0]["desc"] == "下载模型"
    assert (payloads[0]["n"], payloads[0]["total"]) == (45, 100)


def test_stderr_proxy_passes_other_lines_through(worker):
    real = io.StringIO()
    proxy = worker.StderrProxy(real)
    proxy.write("2026-01-01 [INFO] marker: hello world\n")
    proxy.flush()
    assert "hello world" in real.getvalue()


def test_stderr_proxy_dedupes_same_percent(worker):
    worker._EMIT_STREAM = io.StringIO()
    proxy = worker.StderrProxy(io.StringIO())
    for _ in range(5):
        proxy.write("\rFetching 6 files: 100%|##########| 6/6")
        proxy.flush()
    payloads = events(worker)
    assert len(payloads) == 1


def test_to_number(worker):
    assert worker._to_number("42") == 42
    assert worker._to_number("1,024") == 1024
    assert worker._to_number("1.5K") == 1500
    assert worker._to_number("110M") == 110e6
    assert worker._to_number("abc") is None


def test_zh_mapping(worker):
    assert worker._zh("Layout") == "版面分析"
    assert worker._zh("table recognition") == "处理表格"
    assert worker._zh("Fetching") == "下载模型"
    assert worker._zh("某种未知步骤") == "某种未知步骤"


def test_step_wraps_processor(worker):
    calls = []
    worker._EMIT_STREAM = io.StringIO()

    class TextProcessor:
        def __call__(self, document):
            calls.append(document)

    step = worker._Step(TextProcessor(), 0, 4)
    step("doc")
    assert calls == ["doc"]
    payloads = events(worker)
    assert payloads[0]["desc"] == "整理文字"
    assert payloads[0] == {"event": "progress", "desc": "整理文字", "n": 1, "total": 4}


def test_worker_check_mode_runs_without_marker(worker, capsys):
    """--check 在没有 marker 的环境里也要有明确的错误事件，而不是崩掉。"""
    worker._EMIT_STREAM = io.StringIO()
    code = worker.check_engine()
    payloads = events(worker)
    if code == 0:  # 本机真的装了 marker
        assert payloads[-1]["event"] == "done"
    else:
        assert code == 2
        assert payloads[-1]["event"] == "error"


def test_find_llama_server_honors_env(worker, tmp_path, monkeypatch):
    """GUI 会把找到的路径通过环境变量传进来，worker 必须认。"""
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setenv("PDF2MD_LLAMA_SERVER", str(exe))
    monkeypatch.delenv("LLAMA_CPP_BINARY", raising=False)
    assert worker._find_llama_server() == str(exe)


# ------------------------------------------------------------ Windows 自起服务


def test_free_port_is_bindable(worker):
    port = worker._free_port()
    assert 1024 < port < 65536


def test_start_local_server_reports_crash(worker, monkeypatch, tmp_path):
    class Dead:
        returncode = 1

        def poll(self):
            return 1

    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **k: Dead())
    monkeypatch.setattr(worker.tempfile, "gettempdir", lambda: str(tmp_path))
    try:
        worker._start_local_server("llama", "m", "mm")
    except RuntimeError as exc:
        assert "退出" in str(exc)
    else:
        raise AssertionError("进程起不来应当报错")


def test_start_local_server_waits_for_health(worker, monkeypatch, tmp_path):
    class Alive:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            pass

    class Health:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **k: Alive())
    monkeypatch.setattr(worker.urllib.request, "urlopen", lambda *a, **k: Health())
    monkeypatch.setattr(worker.tempfile, "gettempdir", lambda: str(tmp_path))
    proc, url = worker._start_local_server("llama", "m", "mm")
    assert url.startswith("http://127.0.0.1:")
    assert url.endswith("/v1")
