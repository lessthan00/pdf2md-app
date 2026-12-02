"""settings.py 的单元测试：默认值、原子保存、损坏文件、便携模式。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdf2md import settings as settings_module


@pytest.fixture()
def local_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(settings_module, "is_portable", lambda: False)
    return tmp_path


def test_defaults(local_appdata):
    loaded = settings_module.load_settings()
    assert loaded["mode"] == "fast"
    assert loaded["formats"] == ["md", "html"]
    assert loaded["engine_python"] == ""
    assert loaded["llama_server"] == ""


def test_llama_server_roundtrip(local_appdata):
    values = settings_module.load_settings()
    values["llama_server"] = r"C:\\tools\\llama.cpp\\llama-server.exe"
    assert settings_module.save_settings(values)
    assert settings_module.load_settings()["llama_server"] == values["llama_server"]


def test_roundtrip(local_appdata):
    values = settings_module.load_settings()
    values["engine_python"] = r"C:\Users\x\marker-env\Scripts\python.exe"
    values["mode"] = "no_ocr"
    assert settings_module.save_settings(values)

    again = settings_module.load_settings()
    assert again["engine_python"] == values["engine_python"]
    assert again["mode"] == "no_ocr"


def test_saved_in_data_dir(local_appdata):
    settings_module.save_settings(settings_module.load_settings())
    path = settings_module.settings_path()
    assert path.is_file()
    assert path.parent == local_appdata / "PDF2MD"
    assert settings_module.log_dir().is_dir()


def test_corrupt_file_falls_back_to_defaults(local_appdata):
    path = settings_module.settings_path()
    path.write_text("{ not json", encoding="utf-8")
    assert settings_module.load_settings()["mode"] == "fast"


def test_unknown_and_wrong_typed_keys_are_ignored(local_appdata):
    path = settings_module.settings_path()
    path.write_text(json.dumps({"mode": 123, "nonsense": True, "pages": "1-3"}),
                    encoding="utf-8")
    loaded = settings_module.load_settings()
    assert loaded["mode"] == "fast"       # 类型不对 → 用默认值
    assert loaded["pages"] == "1-3"
    assert "nonsense" not in loaded


def test_portable_mode(tmp_path, monkeypatch):
    exe_dir = tmp_path / "app"
    exe_dir.mkdir()
    (exe_dir / settings_module.PORTABLE_MARKER).write_text("", encoding="utf-8")
    monkeypatch.setattr(settings_module, "app_root", lambda: exe_dir)
    monkeypatch.setattr(settings_module, "is_portable", lambda: True)
    assert settings_module.data_dir() == exe_dir / "data"
    assert settings_module.data_dir().is_dir()


def test_data_dir_falls_back_when_localappdata_is_blocked(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.write_text("这里是文件，不是目录", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(blocked))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(settings_module, "is_portable", lambda: False)
    monkeypatch.setattr(settings_module, "app_root", lambda: tmp_path / "app")

    path = settings_module.data_dir()
    assert path.is_dir()
    assert path.parent == home


def test_probe_writable_creates_and_removes(tmp_path):
    target = tmp_path / "a" / "b"
    assert settings_module.probe_writable(target) is True
    assert target.is_dir()
    assert not (target / ".pdf2md-probe").exists()


def test_probe_writable_rejects_file_path(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    assert settings_module.probe_writable(blocked) is False


def test_data_dir_never_uses_temp(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(settings_module, "probe_writable", lambda path: False)
    monkeypatch.setattr(settings_module, "is_portable", lambda: False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    path = settings_module.data_dir()
    # 都不可写时返回首选路径（让写操作显式失败），而不是退到临时目录
    assert path == tmp_path / "local" / settings_module.APP_DIR_NAME
    assert path != Path(tempfile.gettempdir()) / settings_module.APP_DIR_NAME
