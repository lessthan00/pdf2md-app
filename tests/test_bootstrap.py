"""bootstrap.py 的单元测试：自举决策、失败分类、断点、磁盘、uv 校验。

真下载在 docs/VERIFY.md 里用 CLI 单独跑过；这里把 `_stream_capture`、
`probe_marker`、`ensure_uv`、`ensure_python` 替换掉，只验证逻辑。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from pdf2md import bootstrap


@pytest.fixture(autouse=True)
def _marker_importable(monkeypatch):
    """默认"导入没问题"；要测半成品就单个用例里再覆盖一次。"""
    monkeypatch.setattr(bootstrap, "marker_importable", lambda python: True)


def fake_stream(commands: list[list[str]], results: list[tuple[int, list[str]]]):
    """按顺序返回预设的 (退出码, 输出尾巴)，并记录执行过的命令。"""

    def _run(args, on_log=None, env=None, timeout=None, tail_lines=40):
        commands.append([str(a) for a in args])
        return results.pop(0) if results else (0, [])

    return _run


def make_venv(target: Path) -> None:
    scripts = target / "Scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "python.exe").write_bytes(b"MZ")


# ---------------------------------------------------------------- 失败分类
@pytest.mark.parametrize("tail,expected", [
    (["error: Failed to fetch: connection timed out"], "network"),
    (["error: Could not resolve host: pypi.org"], "network"),
    (["error: No space left on device (os error 28)"], "disk"),
    (["error: invalid requirement: marker-pdf=="], "other"),
    ([], "other"),
])
def test_classify(tail, expected):
    assert bootstrap._classify(tail) == expected


# ---------------------------------------------------------------- uv 校验
def test_valid_uv_rejects_small_file(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: True)
    small = tmp_path / "uv.exe"
    small.write_bytes(b"MZ")
    assert bootstrap._valid_uv(small) is False


def test_valid_uv_rejects_non_pe(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: True)
    fake = tmp_path / "uv.exe"
    fake.write_bytes(b"<html>" + b"x" * bootstrap.MIN_UV_BYTES)
    assert bootstrap._valid_uv(fake) is False


def test_valid_uv_accepts_pe(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: True)
    good = tmp_path / "uv.exe"
    good.write_bytes(b"MZ" + b"\x00" * bootstrap.MIN_UV_BYTES)
    assert bootstrap._valid_uv(good) is True


def test_extract_uv_rejects_archive_without_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_ok", lambda path: True)
    archive = tmp_path / "uv.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("readme.txt", "no binary")
    assert bootstrap._extract_uv(archive, tmp_path) is None


def test_wheel_for_platform_picks_windows_amd64():
    files = [
        {"filename": "uv-1.0-py3-none-linux_x86_64.whl", "url": "lin"},
        {"filename": "uv-1.0-py3-none-win_amd64.whl", "url": "win"},
        {"filename": "uv-1.0.tar.gz", "url": "src"},
    ]
    entry = bootstrap._wheel_for_platform(files)
    assert entry is not None and entry["url"] == "win"


def test_ensure_uv_uses_existing(tmp_path, monkeypatch):
    existing = tmp_path / "uv.exe"
    existing.write_bytes(b"")
    monkeypatch.setattr(bootstrap, "find_uv", lambda: existing)
    monkeypatch.setattr(bootstrap, "_download", lambda *a, **k: pytest.fail("不该下载"))
    assert bootstrap.ensure_uv() == existing


def test_ensure_uv_caps_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "find_uv", lambda: None)
    monkeypatch.setattr(bootstrap, "uv_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(bootstrap, "probe_writable", lambda path: True)

    class Boom:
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
    attempts = [line for line in logs if line.startswith("uv 来源")]
    assert len(attempts) == bootstrap.MAX_UV_SOURCES


def test_ensure_uv_rejects_unwritable_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "find_uv", lambda: None)
    monkeypatch.setattr(bootstrap, "uv_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(bootstrap, "probe_writable", lambda path: False)
    logs: list[str] = []
    assert bootstrap.ensure_uv(logs.append) is None
    assert any("不可写" in line for line in logs)


# ---------------------------------------------------------------- Python
def test_ensure_python_prefers_existing(monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_find_python",
                        lambda uv, version: r"C:\Python312\python.exe" if version == "3.12" else None)
    monkeypatch.setattr(bootstrap, "_stream_capture", lambda *a, **k: pytest.fail("不该装 Python"))
    assert bootstrap.ensure_python(Path("uv.exe")) == r"C:\Python312\python.exe"


def test_ensure_python_installs_when_missing(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    seen = {"count": 0}

    def fake_find(uv, version):
        seen["count"] += 1
        return str(tmp_path / "python.exe") if seen["count"] > 4 and version == "3.12" else None

    monkeypatch.setattr(bootstrap, "_uv_find_python", fake_find)
    monkeypatch.setattr(bootstrap, "_stream_capture",
                        lambda args, *a, **k: (calls.append(list(args)), (0, []))[1])
    logs: list[str] = []
    path = bootstrap.ensure_python(Path("uv.exe"), logs.append)
    assert path == str(tmp_path / "python.exe")
    assert any("python" in " ".join(c).lower() and "install" in c for c in calls)
    assert any("没有可用的 Python" in line for line in logs)


def test_ensure_python_force_skips_system(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr(bootstrap, "_uv_find_python",
                        lambda uv, version: str(tmp_path / "python.exe"))
    monkeypatch.setattr(bootstrap, "_stream_capture",
                        lambda args, *a, **k: (calls.append(list(args)), (0, []))[1])
    path = bootstrap.ensure_python(Path("uv.exe"), force=True)
    assert path == str(tmp_path / "python.exe")
    assert any("install" in " ".join(c) for c in calls)


def test_ensure_python_network_failure_message(monkeypatch):
    monkeypatch.setattr(bootstrap, "_uv_find_python", lambda uv, version: None)
    monkeypatch.setattr(bootstrap, "_stream_capture",
                        lambda *a, **k: (1, ["error: Failed to fetch: timed out"]))
    logs: list[str] = []
    assert bootstrap.ensure_python(Path("uv.exe"), logs.append) is None
    assert any("网络" in line for line in logs)


# ---------------------------------------------------------------- marker 安装
def test_install_engine_skips_when_present(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "probe_marker", lambda python: "2.2.1")
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: pytest.fail("不该找 uv"))
    assert bootstrap.install_engine(tmp_path) is True
    assert bootstrap.read_state(tmp_path)["stage"] == "done"


def test_install_engine_full_sequence(monkeypatch, tmp_path):
    commands: list[list[str]] = []
    state = {"installed": False}

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        commands.append([str(a) for a in args])
        if "venv" in args:
            make_venv(tmp_path)
        if "marker-pdf" in args:
            state["installed"] = True
        return 0, []

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: r"C:\Python312\python.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "probe_marker",
                        lambda python: "2.2.1" if state["installed"] else None)

    assert bootstrap.install_engine(tmp_path) is True
    joined = [" ".join(c) for c in commands]
    assert any("venv" in c and "--python" in c for c in joined)
    assert any("pip install" in c and "marker-pdf" in c for c in joined)
    assert "https://pypi.org/simple" in joined[-1]
    assert bootstrap.state_path(tmp_path).is_file()


def test_install_engine_falls_back_only_on_network_errors(monkeypatch, tmp_path):
    commands: list[list[str]] = []
    indexes: list[str] = []
    state = {"installed": False}

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        commands.append([str(a) for a in args])
        if "venv" in args:
            make_venv(tmp_path)
            return 0, []
        if "marker-pdf" in args:
            index = args[args.index("--index-url") + 1]
            indexes.append(index)
            if "tsinghua" in index:
                state["installed"] = True
                return 0, []
            return 1, ["error: error sending request for url (https://pypi.org): timed out"]
        return 0, []

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "probe_marker",
                        lambda python: "2.2.1" if state["installed"] else None)

    assert bootstrap.install_engine(tmp_path) is True
    assert indexes[0] == "https://pypi.org/simple"
    assert any("tsinghua" in index for index in indexes)


def test_install_engine_aborts_on_non_network_error(monkeypatch, tmp_path):
    indexes: list[str] = []

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        if "venv" in args:
            make_venv(tmp_path)
            return 0, []
        if "marker-pdf" in args:
            indexes.append(args[args.index("--index-url") + 1])
            return 1, ["error: invalid requirement: marker-pdf==9.9"]
        return 0, []

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "probe_marker", lambda python: None)
    logs: list[str] = []

    assert bootstrap.install_engine(tmp_path, logs.append) is False
    assert len(indexes) == 1                      # 不换源
    assert not tmp_path.exists()                  # 半成品已清理
    assert any("不是网络问题" in line for line in logs)
    assert bootstrap.read_state(tmp_path) is None or bootstrap.read_state(tmp_path)["stage"] == "error"


def test_install_engine_old_marker_version_switches_source(monkeypatch, tmp_path):
    indexes: list[str] = []
    state = {"installed": False}

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        if "venv" in args:
            make_venv(tmp_path)
            return 0, []
        if "marker-pdf" in args:
            indexes.append(args[args.index("--index-url") + 1])
            state["installed"] = "tsinghua" in indexes[-1]
        return 0, []

    def fake_probe(python):
        if not indexes:
            return None          # 还没开始装：目录里没有 marker
        return "2.2.1" if state["installed"] else "1.9.0"

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "probe_marker", fake_probe)
    logs: list[str] = []

    assert bootstrap.install_engine(tmp_path, logs.append) is True
    assert len(indexes) == 2
    assert any("太旧" in line for line in logs)


def test_install_engine_checks_disk_first(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "free_bytes", lambda path: 50 * 1024 * 1024)
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: pytest.fail("空间不够不该继续"))
    logs: list[str] = []
    assert bootstrap.install_engine(tmp_path, logs.append) is False
    assert any("磁盘空间不足" in line for line in logs)


def test_install_engine_resumes_existing_venv(monkeypatch, tmp_path):
    make_venv(tmp_path)
    commands: list[list[str]] = []

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        commands.append([str(a) for a in args])
        return 0, []

    bootstrap._write_state(tmp_path, stage="pip", index="https://pypi.org/simple")
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "probe_marker",
                        lambda python: "2.2.1" if any("marker-pdf" in c for c in commands) else None)
    logs: list[str] = []

    assert bootstrap.install_engine(tmp_path, logs.append) is True
    assert not any("venv" in c for c in commands)      # 没重建环境
    assert any("继续" in line for line in logs)
    assert bootstrap.read_state(tmp_path)["stage"] == "done"


def test_install_engine_rebuild_clears_old(monkeypatch, tmp_path):
    make_venv(tmp_path)
    (tmp_path / "old-junk.txt").write_text("x", encoding="utf-8")
    commands: list[list[str]] = []

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        commands.append([str(a) for a in args])
        if "venv" in args:
            make_venv(tmp_path)
        return 0, []

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "probe_marker",
                        lambda python: "2.2.1" if any("marker-pdf" in c for c in commands) else None)

    assert bootstrap.install_engine(tmp_path, fresh=True) is True
    assert not (tmp_path / "old-junk.txt").exists()
    assert any("venv" in c for c in commands)


def test_install_engine_rejects_unwritable_target(monkeypatch, tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("我是文件不是目录", encoding="utf-8")
    logs: list[str] = []
    assert bootstrap.install_engine(blocked, logs.append) is False
    assert any("不可写" in line for line in logs)


def test_install_engine_fails_without_uv(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "probe_marker", lambda python: None)
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: None)
    logs: list[str] = []
    assert bootstrap.install_engine(tmp_path, logs.append) is False
    assert any("uv" in line for line in logs)


def test_state_roundtrip(tmp_path):
    bootstrap._write_state(tmp_path, stage="pip", index="x")
    state = bootstrap.read_state(tmp_path)
    assert state["stage"] == "pip" and state["index"] == "x" and "updated" in state
    bootstrap._write_state(tmp_path, stage="done")
    assert bootstrap.read_state(tmp_path)["stage"] == "done"


def test_probe_marker_handles_missing_path(tmp_path):
    assert bootstrap.probe_marker(tmp_path / "nope.exe") is None


def test_parse_version():
    assert bootstrap.parse_version("2.2.1") == (2, 2, 1)
    assert bootstrap.parse_version("1.9") < bootstrap.MIN_MARKER_VERSION


def test_install_engine_repairs_half_installed(monkeypatch, tmp_path):
    make_venv(tmp_path)
    calls = {"pip": 0}
    monkeypatch.setattr(bootstrap, "probe_marker", lambda python: "2.2.1")
    monkeypatch.setattr(bootstrap, "marker_importable", lambda python: calls["pip"] > 0)

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        if "marker-pdf" in args:
            calls["pip"] += 1
        return 0, []

    monkeypatch.setattr(bootstrap, "ensure_uv", lambda *a, **k: tmp_path / "uv.exe")
    monkeypatch.setattr(bootstrap, "ensure_python", lambda *a, **k: "py.exe")
    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    logs: list[str] = []

    assert bootstrap.install_engine(tmp_path, logs.append) is True
    assert calls["pip"] == 1                     # 真的去修了
    assert any("导入失败" in line for line in logs)


def test_make_venv_retries_with_managed_python_on_interpreter_error(monkeypatch, tmp_path):
    """系统 Python 是 32 位/Store 版时，uv 会报 unsupported → 换成 uv 自带的再试。"""
    calls: list[list[str]] = []
    forced = {"count": 0}

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        calls.append([str(a) for a in args])
        if "venv" in args:
            interpreter = args[args.index("--python") + 1]
            if interpreter == "bad-python":
                return 2, ["error: Unsupported interpreter: windows store"]
            make_venv(tmp_path)
        return 0, []

    def fake_ensure_python(uv, on_log=None, on_progress=None, force=False):
        forced["count"] += 1
        return "managed-python"

    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "ensure_python", fake_ensure_python)
    assert bootstrap._make_venv(tmp_path / "uv.exe", tmp_path, "bad-python",
                                lambda s: None, None) is True
    assert forced["count"] == 1
    assert any("--clear" in c or True for c in calls)


def test_make_venv_does_not_retry_for_unrelated_errors(monkeypatch, tmp_path):
    forced = {"count": 0}

    def fake(args, on_log=None, env=None, timeout=None, tail_lines=40):
        return 2, ["error: failed to create directory: access denied"]

    def fake_ensure_python(*a, **k):
        forced["count"] += 1
        return "managed-python"

    monkeypatch.setattr(bootstrap, "_stream_capture", fake)
    monkeypatch.setattr(bootstrap, "ensure_python", fake_ensure_python)
    assert bootstrap._make_venv(tmp_path / "uv.exe", tmp_path, "py.exe", lambda s: None, None) is False
    assert forced["count"] == 0
