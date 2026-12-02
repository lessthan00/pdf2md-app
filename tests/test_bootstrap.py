"""bootstrap.py 的单元测试：uv/Python/marker 的现装流程。

思路：把真正跑命令的 `_stream`、探测 `probe_marker`、查找 `find_uv`
都替换掉，只验证决策与顺序；真下载在 docs/VERIFY.md 里用 CLI 单独跑过。
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from pdf2md import bootstrap


# ---------------------------------------------------------------- uv
def test_wheel_for_platform_picks_windows_amd64():
    files = [
        {"filename": "uv-1.0-py3-none-linux_x86_64.whl", "url": "lin"},
        {"filename": "uv-1.0-py3-none-win_amd64.whl", "url": "win"},
        {"filename": "uv-1.0.tar.gz", "url": "src"},
    ]
    entry = bootstrap._wheel_for_platform(files)
    assert entry is not None
    assert entry["url"] == "win"


def test_wheel_for_platform_none_when_no_match():
    assert bootstrap._wheel_for_platform([{"filename": "uv-1.0.tar.gz"}]) is None


def test_extract_uv_from_wheel_layout(tmp_path, monkeypatch):
    archive = tmp_path / "uv.whl"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("uv-1.0.data/scripts/uv.exe", b"MZ fake uv")
        bundle.writestr("uv/__init__.py", "")

    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: Path(path).is_file())
    found = bootstrap._extract_uv(archive, tmp_path)
    assert found is not None
    assert found.name == "uv.exe"
    assert found.read_bytes() == b"MZ fake uv"


def test_extract_uv_from_github_zip_layout(tmp_path, monkeypatch):
    archive = tmp_path / "uv.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("uv.exe", b"MZ github uv")
    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: True)
    found = bootstrap._extract_uv(archive, tmp_path)
    assert found is not None and found.name == "uv.exe"


def test_extract_uv_rejects_bad_zip(tmp_path, monkeypatch):
    archive = tmp_path / "bad.whl"
    archive.write_bytes(b"not a zip")
    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: True)
    assert bootstrap._extract_uv(archive, tmp_path) is None


def test_ensure_uv_uses_existing(tmp_path, monkeypatch):
    existing = tmp_path / "uv.exe"
    existing.write_bytes(b"")
    monkeypatch.setattr(bootstrap, "find_uv", lambda: existing)
    monkeypatch.setattr(bootstrap, "_download", lambda *a, **k: pytest.fail("不该下载"))
    assert bootstrap.ensure_uv() == existing


def test_ensure_uv_gives_up_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bootstrap, "find_uv", lambda: None)
    monkeypatch.setattr(bootstrap, "uv_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(bootstrap, "UV_JSON_MIRRORS", ("https://invalid.local/pypi/uv/json",))

    class Boom:
        def __init__(self, *a, **k):
            pass

        def read(self, *a, **k):
            raise OSError("no network")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", lambda *a, **k: Boom())
    monkeypatch.setattr(bootstrap, "_download", lambda *a, **k: False)
    logs: list[str] = []
    assert bootstrap.ensure_uv(logs.append) is None
    assert any("失败" in line for line in logs)


# ---------------------------------------------------------------- Python
def test_ensure_python_prefers_existing(monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_find_python",
                        lambda uv, version: r"C:\Python312\python.exe" if version == "3.12" else None)
    monkeypatch.setattr(bootstrap, "_stream", lambda *a, **k: pytest.fail("不该装 Python"))
    assert bootstrap.ensure_python(__import__("pathlib").Path("uv.exe")) == r"C:\Python312\python.exe"


def test_ensure_python_installs_when_missing(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    found = {"count": 0}

    def fake_find(uv, version):
        found["count"] += 1
        # 第一次全找不到，装完之后能找到 3.12
        return str(tmp_path / "python.exe") if found["count"] > 4 and version == "3.12" else None

    monkeypatch.setattr(bootstrap, "_uv_find_python", fake_find)
    monkeypatch.setattr(bootstrap, "_stream",
                        lambda args, *a, **k: (calls.append(list(args)), 0)[1])
    logs: list[str] = []
    path = bootstrap.ensure_python(__import__("pathlib").Path("uv.exe"), logs.append)
    assert path == str(tmp_path / "python.exe")
    assert any("python" in " ".join(c).lower() and "install" in c for c in calls)
    assert any("没有可用的 Python" in line for line in logs)


def test_ensure_python_reports_failure(monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_find_python", lambda uv, version: None)
    monkeypatch.setattr(bootstrap, "_stream", lambda *a, **k: 1)
    logs: list[str] = []
    assert bootstrap.ensure_python(__import__("pathlib").Path("uv.exe"), logs.append) is None
    assert any("失败" in line for line in logs)


# ---------------------------------------------------------------- marker
def test_install_engine_skips_when_present(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "probe_marker", lambda python: "2.2.1")
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: pytest.fail("不该找 uv"))
    assert bootstrap.install_engine(tmp_path) is True


def test_install_engine_full_sequence(monkeypatch, tmp_path):
    commands: list[list[str]] = []
    state = {"installed": False}

    def fake_stream(args, *a, **k):
        commands.append([str(x) for x in args])
        if "venv" in args:
            scripts = tmp_path / "Scripts"
            scripts.mkdir(exist_ok=True)
            (scripts / "python.exe").write_bytes(b"")
        if "install" in args and "marker-pdf" in args:
            state["installed"] = True
        return 0

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: r"C:\Python312\python.exe")
    monkeypatch.setattr(bootstrap, "_stream", fake_stream)
    monkeypatch.setattr(bootstrap, "probe_marker",
                        lambda python: "2.2.1" if state["installed"] else None)

    assert bootstrap.install_engine(tmp_path) is True
    joined = [" ".join(c) for c in commands]
    assert any("venv" in c and "--python" in c for c in joined)
    assert any("pip install" in c and "marker-pdf" in c for c in joined)
    assert "https://pypi.org/simple" in joined[-1]


def test_install_engine_falls_back_to_mirror(monkeypatch, tmp_path):
    indexes: list[str] = []
    state = {"installed": False}

    def fake_stream(args, *a, **k):
        if "venv" in args:
            (tmp_path / "Scripts").mkdir(exist_ok=True)
            (tmp_path / "Scripts" / "python.exe").write_bytes(b"")
            return 0
        if "marker-pdf" in args:
            index = args[args.index("--index-url") + 1]
            indexes.append(index)
            if "tsinghua" in index:
                state["installed"] = True
                return 0
            return 1
        return 0

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream", fake_stream)
    monkeypatch.setattr(bootstrap, "probe_marker",
                        lambda python: "2.2.1" if state["installed"] else None)

    assert bootstrap.install_engine(tmp_path) is True
    assert indexes[0] == "https://pypi.org/simple"
    assert any("tsinghua" in index for index in indexes)


def test_install_engine_fails_without_uv(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "probe_marker", lambda python: None)
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: None)
    logs: list[str] = []
    assert bootstrap.install_engine(tmp_path, logs.append) is False
    assert any("uv" in line for line in logs)


def test_probe_marker_handles_missing_path(tmp_path):
    assert bootstrap.probe_marker(tmp_path / "nope.exe") is None


def test_install_engine_rejects_unwritable_target(monkeypatch, tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("I am a file, not a directory", encoding="utf-8")
    logs: list[str] = []
    assert bootstrap.install_engine(blocked, logs.append) is False
    assert any("不可写" in line for line in logs)
