"""llama-server 一键安装的单元测试（不联网：urllib 和试跑都替换掉）。"""

from __future__ import annotations

import io
import json
import urllib.error
import zipfile
from pathlib import Path

import pytest

from pdf2md import llama as llama_module
from pdf2md.llama import (installed_llama_version, install_llama_server,
                          probe_llama_server)

ASSET = "llama-b99999-bin-win-cpu-x64.zip"


def make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def good_zip(extra: dict[str, bytes] | None = None) -> bytes:
    entries = {
        "llama-server.exe": b"MZ" + b"\0" * 4096,
        "llama-common.dll": b"MZ" + b"\0" * 2048,
        "ggml.dll": b"MZ" + b"\0" * 1024,
        "LICENSE-LLVM-OpenMP": b"license text",
    }
    entries.update(extra or {})
    return make_zip(entries)


def release_payload(name: str = ASSET) -> list[dict]:
    return [{
        "tag_name": "b99999",
        "draft": False,
        "prerelease": True,
        "assets": [
            {"name": "llama-b99999-bin-win-cuda-12.4-x64.zip", "size": 100,
             "browser_download_url": "https://example/cuda.zip"},
            {"name": name, "size": 24_000_000,
             "browser_download_url": "https://example/cpu.zip"},
        ],
    }]


class FakeResponse:
    def __init__(self, data: bytes, status: int = 200, headers: dict | None = None) -> None:
        self._data = data
        self.status = status
        self.headers = headers or {}

    def read(self, amount: int = -1) -> bytes:
        if amount is None or amount < 0:
            chunk, self._data = self._data, b""
            return chunk
        chunk, self._data = self._data[:amount], self._data[amount:]
        return chunk

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    """测试一律离线：包大小门槛调小，磁盘预检跳过，默认装到临时目录。"""
    monkeypatch.setattr(llama_module, "MIN_ZIP_BYTES", 16)
    monkeypatch.setattr(llama_module, "DISK_NEED_BYTES", 0)
    monkeypatch.setattr(llama_module, "llama_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(llama_module, "probe_llama_server", lambda exe, timeout=60: "1.1.0-dev")
    # 机器上真装了 llama-server 时别让它短路下载逻辑
    monkeypatch.setattr(llama_module, "find_llama_server", lambda configured=None: None)
    # 模型：目录指到临时区，大小门槛调小，磁盘预检跳过
    monkeypatch.setattr(llama_module, "model_dir", lambda: tmp_path / "models")
    monkeypatch.setattr(llama_module, "MIN_MODEL_BYTES",
                        {name: 16 for name in llama_module.MODEL_FILES})
    monkeypatch.setattr(llama_module, "DISK_MODEL_BYTES", 0)


def fake_network(monkeypatch, *, api: list[dict] | None = None,
                 files: dict[str, bytes] | None = None,
                 fail_prefixes: tuple[str, ...] = ()) -> list[str]:
    """把 _open 换成假网络；返回实际请求过的 URL 列表。"""
    seen: list[str] = []

    def fake_open(request, timeout=30):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        seen.append(url)
        if any(url.startswith(prefix) for prefix in fail_prefixes):
            raise urllib.error.URLError("模拟网络失败")
        if "api.github.com" in url:
            return FakeResponse(json.dumps(api or release_payload()).encode("utf-8"))
        for suffix, data in (files or {}).items():
            if url.endswith(suffix):
                return FakeResponse(data)
        raise urllib.error.URLError(f"没有这个地址：{url}")

    monkeypatch.setattr(llama_module, "_open", fake_open)
    return seen


def test_install_downloads_extracts_and_verifies(tmp_path, monkeypatch):
    logs: list[str] = []
    progress: list[tuple[str, int, int]] = []
    seen = fake_network(monkeypatch, files={"cpu.zip": good_zip()})

    exe = install_llama_server(tmp_path / "bin", logs.append,
                               lambda *a: progress.append(a))

    assert exe == tmp_path / "bin" / "llama-server.exe"
    assert exe.is_file()
    assert (tmp_path / "bin" / "llama-common.dll").is_file()
    assert not (tmp_path / "bin" / "LICENSE-LLVM-OpenMP").exists()
    marker = (tmp_path / "bin" / ".llama-version").read_text(encoding="utf-8")
    assert "b99999" in marker
    assert any("下载完成" in line for line in logs)
    assert any(stage == "下载 llama-server" for stage, _, _ in progress)
    assert any(seen_url.endswith("cpu.zip") for seen_url in seen)


def test_install_skips_when_already_present(tmp_path, monkeypatch):
    target = tmp_path / "bin"
    target.mkdir()
    (target / "llama-server.exe").write_bytes(b"MZ")

    def fail(*args, **kwargs):
        raise AssertionError("已经有可用的，不该再联网")

    monkeypatch.setattr(llama_module, "_open", fail)
    assert install_llama_server(target) == target / "llama-server.exe"


def test_install_reuses_external_llama_server(tmp_path, monkeypatch):
    """用户自己装了 CUDA 版就用他那份，不重复下一份 CPU 版。"""
    external = tmp_path / "ext" / "llama-server.exe"
    external.parent.mkdir()
    external.write_bytes(b"MZ")
    monkeypatch.setattr(llama_module, "find_llama_server", lambda configured=None: external)

    def fail(*args, **kwargs):
        raise AssertionError("已有可用的，不该再下载")

    monkeypatch.setattr(llama_module, "_open", fail)
    assert install_llama_server(tmp_path / "bin") == external


def test_install_prefers_cpu_asset_and_ignores_cuda(tmp_path, monkeypatch):
    fake_network(monkeypatch, files={"cpu.zip": good_zip()},
                 api=release_payload())
    exe = install_llama_server(tmp_path / "bin")
    assert exe is not None


def test_install_survives_incomplete_read(tmp_path, monkeypatch):
    """镜像半路断流（IncompleteRead）要换下一个来源，不能把异常抛给界面。"""
    import http.client

    logs: list[str] = []
    calls = {"download": 0}

    def fake_open(request, timeout=30):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if "api.github.com" in url:
            return FakeResponse(json.dumps(release_payload()).encode("utf-8"))
        calls["download"] += 1
        if calls["download"] == 1:
            class Broken(FakeResponse):
                def read(self, amount: int = -1) -> bytes:
                    raise http.client.IncompleteRead(b"partial")

            return Broken(b"")
        return FakeResponse(good_zip())

    monkeypatch.setattr(llama_module, "_open", fake_open)
    exe = install_llama_server(tmp_path / "bin", logs.append)
    assert exe is not None
    assert calls["download"] == 2


def test_api_survives_incomplete_read(tmp_path, monkeypatch):
    """查 release 时连接半路断（很常见），要换下一个入口重试。"""
    import http.client

    logs: list[str] = []
    monkeypatch.setattr(llama_module, "MIRRORS", ("https://a/", "https://b/"))
    calls = {"n": 0}

    def fake_open(request, timeout=30):
        calls["n"] += 1
        if calls["n"] == 1:
            class Broken(FakeResponse):
                def read(self, amount: int = -1) -> bytes:
                    raise http.client.IncompleteRead(b"partial")

            return Broken(b"")
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if "api.github.com" in url:
            return FakeResponse(json.dumps(release_payload()).encode("utf-8"))
        return FakeResponse(good_zip())

    monkeypatch.setattr(llama_module, "_open", fake_open)
    exe = install_llama_server(tmp_path / "bin", logs.append)
    assert exe is not None
    assert any("查询 release 失败" in line for line in logs)


def test_install_returns_none_when_release_has_no_cpu_asset(tmp_path, monkeypatch):
    logs: list[str] = []
    release = release_payload("llama-b99999-bin-win-cuda-12.4-x64.zip")
    fake_network(monkeypatch, api=release)
    assert install_llama_server(tmp_path / "bin", logs.append) is None
    assert any("没找到" in line for line in logs)


def test_install_retries_next_mirror(tmp_path, monkeypatch):
    logs: list[str] = []
    fake_network(monkeypatch, files={"cpu.zip": good_zip()},
                 fail_prefixes=("https://ghfast.top/",))
    monkeypatch.setattr(llama_module, "MIRRORS",
                        ("https://ghfast.top/", "", "https://gh-proxy.com/"))
    exe = install_llama_server(tmp_path / "bin", logs.append)
    assert exe is not None
    assert any("查询 release 失败" in line for line in logs)


def test_install_rejects_zip_without_server(tmp_path, monkeypatch):
    logs: list[str] = []
    broken = make_zip({"readme.txt": b"x" * 64})
    fake_network(monkeypatch, files={"cpu.zip": broken})
    assert install_llama_server(tmp_path / "bin", logs.append) is None
    assert any("llama-server.exe" in line for line in logs)
    assert not list(tmp_path.glob("llama-staging-*"))


def test_install_rejects_non_zip(tmp_path, monkeypatch):
    logs: list[str] = []
    fake_network(monkeypatch, files={"cpu.zip": b"<html>blocked</html>"})
    assert install_llama_server(tmp_path / "bin", logs.append) is None
    assert any("不是 zip" in line for line in logs)


def test_install_cleans_up_when_binary_will_not_start(tmp_path, monkeypatch):
    logs: list[str] = []
    monkeypatch.setattr(llama_module, "probe_llama_server", lambda exe, timeout=60: None)
    fake_network(monkeypatch, files={"cpu.zip": good_zip()})
    assert install_llama_server(tmp_path / "bin", logs.append) is None
    assert any("起不来" in line for line in logs)
    assert not (tmp_path / "bin" / "llama-server.exe").exists()


def test_extraction_does_not_escape_target(tmp_path, monkeypatch):
    evil = good_zip({"../../evil.exe": b"MZ"})
    fake_network(monkeypatch, files={"cpu.zip": evil})
    exe = install_llama_server(tmp_path / "bin")
    assert exe is not None
    assert (tmp_path / "bin" / "evil.exe").is_file()
    assert not (tmp_path / "evil.exe").exists()


def test_installed_version_marker(tmp_path, monkeypatch):
    target = tmp_path / "bin"
    target.mkdir()
    (target / ".llama-version").write_text("b99999 1.1.0-dev\n", encoding="utf-8")
    assert "b99999" in (installed_llama_version() or "")


def test_probe_reports_version_string(tmp_path):
    """真调用一次：没有 llama-server 时返回 None（不抛异常）。"""
    assert probe_llama_server(tmp_path / "nope.exe", timeout=5) is None


# ---------------------------------------------------------------- Surya 模型

GGUF = b"GGUF" + b"\0" * 64


def model_network(monkeypatch, files=None, fail_bases=(), api_ok=True):
    files = files or {}

    def fake_open(request, timeout=30):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if any(url.startswith(base) for base in fail_bases):
            raise urllib.error.URLError("模拟失败")
        if "/api/models/" in url:
            if not api_ok:
                raise urllib.error.URLError("模拟失败")
            return FakeResponse(b"{}")
        for name, data in files.items():
            if name in url:
                return FakeResponse(data)
        raise urllib.error.URLError(f"没有这个地址：{url}")

    monkeypatch.setattr(llama_module, "_open", fake_open)


def test_model_install_downloads_both_files(tmp_path, monkeypatch):
    logs: list[str] = []
    model_network(monkeypatch, {name: GGUF for name in llama_module.MODEL_FILES})
    paths = llama_module.install_surya_model(tmp_path / "models", logs.append)
    assert paths is not None
    assert all(path.is_file() for path in paths)
    assert any("下载 Surya 模型" in line for line in logs)


def test_model_install_reuses_existing_files(tmp_path, monkeypatch):
    folder = tmp_path / "models"
    folder.mkdir()
    for name in llama_module.MODEL_FILES:
        (folder / name).write_bytes(GGUF)

    def fail(*args, **kwargs):
        raise AssertionError("模型已存在，不该再联网")

    monkeypatch.setattr(llama_module, "_open", fail)
    assert llama_module.install_surya_model(folder) is not None


def test_model_install_rejects_non_gguf(tmp_path, monkeypatch):
    logs: list[str] = []
    model_network(monkeypatch, {name: b"<html>blocked</html>" for name in llama_module.MODEL_FILES})
    assert llama_module.install_surya_model(tmp_path / "models", logs.append) is None
    assert any("不行" in line or "校验失败" in line for line in logs)


def test_model_install_falls_back_to_mirror(tmp_path, monkeypatch):
    logs: list[str] = []
    monkeypatch.setattr(llama_module, "MODEL_BASES",
                        ("https://huggingface.co", "https://hf-mirror.com"))
    model_network(monkeypatch, {name: GGUF for name in llama_module.MODEL_FILES},
                  fail_bases=("https://huggingface.co",))
    assert llama_module.install_surya_model(tmp_path / "models", logs.append) is not None
    assert any("连不上" in line for line in logs)


def test_model_download_resumes_from_partial(tmp_path, monkeypatch):
    folder = tmp_path / "models"
    folder.mkdir()
    part = folder / "surya-2.5.gguf.part"
    part.write_bytes(b"GGUF" + b"A" * 30)  # 34 字节
    rest = b"B" * 20
    seen: list[str | None] = []

    def fake_open(request, timeout=30):
        if "/api/models/" in request.full_url:
            return FakeResponse(b"{}")
        seen.append(request.headers.get("Range"))
        return FakeResponse(rest, status=206,
                            headers={"Content-Length": str(len(rest))})

    monkeypatch.setattr(llama_module, "_open", fake_open)
    llama_module._download_model_file("https://x", "surya-2.5.gguf", part,
                                      lambda line: None, lambda *a: None)
    assert seen == ["bytes=34-"]
    assert part.read_bytes() == b"GGUF" + b"A" * 30 + rest


def test_balanced_stack_needs_llama(tmp_path, monkeypatch):
    monkeypatch.setattr(llama_module, "install_llama_server", lambda *a, **k: None)
    exe, models_ok = llama_module.install_balanced_stack(tmp_path, tmp_path / "models")
    assert exe is None
    assert models_ok is False


def test_balanced_stack_installs_both(tmp_path, monkeypatch):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(llama_module, "install_llama_server", lambda *a, **k: exe)
    model_network(monkeypatch, {name: GGUF for name in llama_module.MODEL_FILES})
    got_exe, models_ok = llama_module.install_balanced_stack(tmp_path, tmp_path / "models")
    assert got_exe == exe
    assert models_ok is True
