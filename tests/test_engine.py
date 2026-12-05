"""engine.py 的单元测试：引擎发现顺序、任务子进程协议、取消、报错。

这些用例用当前解释器冒充"引擎"，用假 worker 冒充 marker，因此不需要
本机真的装 marker —— CI/裸机上也能跑。
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from pdf2md import engine as engine_module
from pdf2md.engine import (ConversionJob, Engine, discover_engine, engine_env,
                           find_llama_server, mode_needs_llama, probe_engine,
                           resolve_llama_path, smoke_engine)


def write_worker(path: Path, body: str) -> Path:
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


GOOD_WORKER = """
    import json, os, sys
    args = sys.argv
    out_dir = args[args.index("--out-dir") + 1]
    def emit(**kw):
        print(json.dumps(kw, ensure_ascii=False), flush=True)
    emit(event="status", message="假装在转换")
    emit(event="progress", desc="版面分析", n=1, total=3)
    emit(event="log", line="一行日志")
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, "demo.md")
    open(target, "w", encoding="utf-8").write("# demo")
    emit(event="done", outputs=[target], page_count=2, elapsed=0.4)
"""

FAIL_WORKER = """
    import json, sys
    def emit(**kw):
        print(json.dumps(kw, ensure_ascii=False), flush=True)
    emit(event="error", message="模型没下载完")
    sys.exit(2)
"""

CRASH_WORKER = """
    import sys
    print("Traceback (most recent call last):", file=sys.stderr)
    print("Exception: boom", file=sys.stderr)
    sys.exit(1)
"""


def make_job(tmp_path: Path, worker: Path, monkeypatch, **kwargs) -> ConversionJob:
    monkeypatch.setattr(engine_module, "worker_script", lambda: worker)
    source = tmp_path / "输入.pdf"
    source.write_bytes(b"%PDF-1.4 fake")
    engine = Engine(python=Path(sys.executable), source="测试", version="test")
    job = ConversionJob(engine, source, tmp_path / "out", **kwargs)
    return job


def test_discover_prefers_env_override(tmp_path, monkeypatch):
    fake_python = tmp_path / "python.exe"
    fake_python.write_bytes(b"")

    def fake_probe(path):
        return "2.2.1" if str(fake_python) == str(path) else None

    monkeypatch.setenv("PDF2MD_ENGINE_PYTHON", str(fake_python))
    monkeypatch.setattr(engine_module, "probe_version", fake_probe)
    found = discover_engine("")
    assert found is not None
    assert found.python == fake_python
    assert found.version == "2.2.1"
    assert "环境变量" in found.label


def test_discover_returns_none_when_nothing_works(monkeypatch):
    monkeypatch.delenv("PDF2MD_ENGINE_PYTHON", raising=False)
    monkeypatch.setattr(engine_module, "probe_version", lambda path: None)
    assert discover_engine("") is None


def test_probe_rejects_missing_path(tmp_path):
    assert probe_engine(tmp_path / "nope" / "python.exe") is False


def test_probe_rejects_empty_file(tmp_path):
    empty = tmp_path / "python.exe"
    empty.write_bytes(b"")
    assert probe_engine(empty) is False


def test_job_success_collects_outputs_and_events(tmp_path, monkeypatch):
    worker = write_worker(tmp_path / "good.py", GOOD_WORKER)
    events, logs = [], []
    job = make_job(tmp_path, worker, monkeypatch,
                   on_event=events.append, on_log=logs.append)
    code = job.run()

    assert code == 0
    assert job.error is None
    assert [p.name for p in job.outputs] == ["demo.md"]
    assert job.outputs[0].is_file()
    assert job.page_count == 2
    kinds = [e.get("event") for e in events]
    assert "status" in kinds and "progress" in kinds and "done" in kinds
    assert any("一行日志" in line for line in logs)


def test_job_reports_worker_error(tmp_path, monkeypatch):
    worker = write_worker(tmp_path / "fail.py", FAIL_WORKER)
    job = make_job(tmp_path, worker, monkeypatch)
    code = job.run()

    assert code == 2
    assert job.error == "模型没下载完"


def test_job_falls_back_to_stderr_when_no_error_event(tmp_path, monkeypatch):
    worker = write_worker(tmp_path / "crash.py", CRASH_WORKER)
    job = make_job(tmp_path, worker, monkeypatch)
    job.run()

    assert job.error is not None
    assert "Traceback" in job.error or "boom" in job.error


def test_job_without_worker_script(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "worker_script", lambda: None)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF")
    job = ConversionJob(Engine(python=Path(sys.executable)), source, tmp_path / "out")
    assert job.run() == 3
    assert "worker" in (job.error or "") or "脚本" in (job.error or "")


def test_job_passes_pages_and_flags(tmp_path, monkeypatch):
    worker = write_worker(tmp_path / "echo.py", """
        import json, sys
        args = sys.argv
        out_dir = args[args.index("--out-dir") + 1]
        def emit(**kw):
            print(json.dumps(kw, ensure_ascii=False), flush=True)
        emit(event="log", line="ARGS=" + "|".join(args[1:]))
        emit(event="done", outputs=[], page_count=0, elapsed=0.1)
    """)
    logs: list[str] = []
    job = make_job(tmp_path, worker, monkeypatch, pages=[0, 1, 4],
                   no_images=True, keep_headers_footers=True, on_log=logs.append)
    job.run()
    joined = "\n".join(logs)
    assert "|--pages|0,1,4|" in joined
    assert "|--no-images" in joined
    assert "|--keep-headers" in joined


def test_engine_label():
    plain = Engine(python=Path("C:/x/python.exe"))
    assert plain.label == "marker"
    full = Engine(python=Path("C:/x/python.exe"), source="设置里指定", version="2.2.1")
    assert full.label == "marker 2.2.1 · 设置里指定"
    assert full.marker_home == Path("C:/x/python.exe").parent.parent


def test_uv_path_returns_existing_executable():
    found = engine_module.uv_path()
    if found is not None:
        assert Path(found).is_file()


def test_discover_uses_engine_dir(tmp_path, monkeypatch):
    engine_py = tmp_path / "engine" / "Scripts" / "python.exe"
    engine_py.parent.mkdir(parents=True)
    engine_py.write_bytes(b"MZ")
    monkeypatch.delenv("PDF2MD_ENGINE_PYTHON", raising=False)
    monkeypatch.setattr(engine_module, "probe_version",
                        lambda path: "2.2.1" if str(path) == str(engine_py) else None)
    found = discover_engine("", str(tmp_path / "engine"))
    assert found is not None
    assert found.python == engine_py
    assert found.source == "设置里的引擎目录"


def _fake_run(stdout: str, returncode: int = 0, stderr: str = ""):
    class Result:
        pass

    result = Result()
    result.returncode = returncode
    result.stdout = stdout
    result.stderr = stderr
    return lambda *a, **k: result


def test_smoke_engine_ok(monkeypatch):
    monkeypatch.setattr(engine_module.subprocess, "run", _fake_run("2.2.1\n"))
    ok, note = smoke_engine(Engine(python=Path("python.exe")))
    assert ok is True
    assert "2.2.1" in note


def test_smoke_engine_old_version_warns(monkeypatch):
    monkeypatch.setattr(engine_module.subprocess, "run", _fake_run("1.9.0\n"))
    ok, note = smoke_engine(Engine(python=Path("python.exe")))
    assert ok is True
    assert "偏旧" in note


def test_smoke_engine_import_failure(monkeypatch):
    monkeypatch.setattr(engine_module.subprocess, "run",
                        _fake_run("", returncode=1, stderr="ModuleNotFoundError: marker"))
    ok, note = smoke_engine(Engine(python=Path("python.exe")))
    assert ok is False
    assert "marker" in note


# ---------------------------------------------------------------- llama-server


def _fake_llama(tmp_path: Path) -> Path:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ fake")
    return exe


def test_find_llama_server_uses_configured_path(tmp_path, monkeypatch):
    exe = _fake_llama(tmp_path)
    monkeypatch.delenv("PDF2MD_LLAMA_SERVER", raising=False)
    monkeypatch.delenv("LLAMA_CPP_BINARY", raising=False)
    monkeypatch.setattr(engine_module.shutil, "which", lambda name: None)
    assert find_llama_server(str(exe)) == exe
    assert find_llama_server(str(tmp_path)) == exe  # 填目录也认


def test_find_llama_server_uses_env(tmp_path, monkeypatch):
    exe = _fake_llama(tmp_path)
    monkeypatch.setenv("PDF2MD_LLAMA_SERVER", str(exe))
    monkeypatch.setattr(engine_module.shutil, "which", lambda name: None)
    assert find_llama_server() == exe


def test_find_llama_server_falls_back_to_path(tmp_path, monkeypatch):
    exe = _fake_llama(tmp_path)
    monkeypatch.delenv("PDF2MD_LLAMA_SERVER", raising=False)
    monkeypatch.delenv("LLAMA_CPP_BINARY", raising=False)
    monkeypatch.setattr(engine_module.shutil, "which",
                        lambda name: str(exe) if name.startswith("llama-server") else None)
    assert find_llama_server() == exe


def test_find_llama_server_returns_none_when_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("PDF2MD_LLAMA_SERVER", raising=False)
    monkeypatch.delenv("LLAMA_CPP_BINARY", raising=False)
    monkeypatch.setattr(engine_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(engine_module, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(engine_module.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert find_llama_server() is None


def test_engine_env_injects_llama_binary(tmp_path):
    exe = _fake_llama(tmp_path)
    env = engine_env(str(exe))
    assert env["LLAMA_CPP_BINARY"] == str(exe)


def test_engine_env_pins_llamacpp_backend(tmp_path, monkeypatch):
    """NVIDIA 机器上 surya 默认去起 vllm 容器（会失败降级），有 llama-server 就钉成 llamacpp。"""
    exe = _fake_llama(tmp_path)
    monkeypatch.delenv("SURYA_INFERENCE_BACKEND", raising=False)
    assert engine_env(str(exe))["SURYA_INFERENCE_BACKEND"] == "llamacpp"


def test_engine_env_respects_explicit_backend(tmp_path, monkeypatch):
    exe = _fake_llama(tmp_path)
    monkeypatch.setenv("SURYA_INFERENCE_BACKEND", "vllm")
    assert engine_env(str(exe))["SURYA_INFERENCE_BACKEND"] == "vllm"


def test_engine_env_points_to_local_models(tmp_path, monkeypatch):
    """模型下好后就别让 surya 再连 Hugging Face（国内常连不上）。"""
    exe = _fake_llama(tmp_path)
    model = tmp_path / "surya-2.5.gguf"
    mmproj = tmp_path / "surya-2.5-mmproj.gguf"
    model.write_bytes(b"GGUF")
    mmproj.write_bytes(b"GGUF")
    monkeypatch.setattr(engine_module, "surya_model_files", lambda: (model, mmproj))
    env = engine_env(str(exe))
    assert env["SURYA_GGUF_LOCAL_MODEL_PATH"] == str(model)
    assert env["SURYA_GGUF_LOCAL_MMPROJ_PATH"] == str(mmproj)


def test_engine_env_without_llama_keeps_env_clean(monkeypatch):
    monkeypatch.delenv("LLAMA_CPP_BINARY", raising=False)
    monkeypatch.setattr(engine_module, "configured_llama_server", lambda settings=None: None)
    assert "LLAMA_CPP_BINARY" not in engine_env()


def test_job_passes_llama_server_to_worker_env(tmp_path, monkeypatch):
    exe = _fake_llama(tmp_path)
    worker = write_worker(tmp_path / "llama.py", """
        import json, os
        def emit(**kw):
            print(json.dumps(kw, ensure_ascii=False), flush=True)
        emit(event="log", line="LLAMA=" + (os.environ.get("LLAMA_CPP_BINARY") or ""))
        emit(event="done", outputs=[], page_count=0, elapsed=0.1)
    """)
    logs: list[str] = []
    job = make_job(tmp_path, worker, monkeypatch, llama_server=exe, on_log=logs.append)
    assert job.run() == 0
    assert any(str(exe) in line for line in logs)


def test_mode_needs_llama():
    assert mode_needs_llama("balanced")
    assert mode_needs_llama("vllm")
    assert not mode_needs_llama("fast")
    assert not mode_needs_llama("no_ocr")


def test_resolve_llama_path_is_strict(tmp_path, monkeypatch):
    """界面里“检测”只认填的那一条，不能偷偷回落到环境变量/PATH。"""
    monkeypatch.setenv("PDF2MD_LLAMA_SERVER", str(_fake_llama(tmp_path)))
    assert resolve_llama_path(tmp_path / "missing.exe") is None
    assert resolve_llama_path(tmp_path / "llama-server.exe") is not None
    assert resolve_llama_path(str(tmp_path)) is not None
