"""界面状态相关的回归测试（需要能建 tkinter 窗口，没有就跳过）。"""

from __future__ import annotations

import tkinter as tk

import pytest

from pdf2md import gui as gui_module
from pdf2md import settings as settings_module

try:  # pragma: no cover - 无显示环境时跳过
    _root = tk.Tk()
    _root.destroy()
    HAS_TK = True
except Exception:  # noqa: BLE001
    HAS_TK = False

pytestmark = pytest.mark.skipif(not HAS_TK, reason="没有可用的 tkinter 显示环境")


@pytest.fixture()
def isolated_settings(tmp_path, monkeypatch):
    """设置落到临时目录，别动用户真实配置。"""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(settings_module, "data_dir", lambda: data)
    monkeypatch.setattr(settings_module, "settings_path", lambda: data / "settings.json")
    monkeypatch.setattr(gui_module, "data_dir", lambda: data)
    monkeypatch.setattr(gui_module, "save_settings", lambda s: True)
    monkeypatch.setattr(gui_module.runlog, "configure", lambda *a, **k: None)
    monkeypatch.setattr(gui_module, "log_file", lambda suffix="": data / "run.log")
    return data


def test_restores_custom_output_dir(isolated_settings):
    """回归：指定目录 + 输出路径，重启后要能恢复。"""
    saved = settings_module.load_settings()
    saved.update(out_mode="custom", out_dir=r"C:\出\md", pages="1-5", mode="no_ocr",
                 inline_images=True, keep_headers=True)
    settings_module.save_settings(saved)

    root = tk.Tk()
    try:
        app = gui_module.PDF2MDApp(root)
        assert app.out_mode.get() == "custom"
        assert app.out_entry.get() == r"C:\出\md"
        assert app.pages_entry.get() == "1-5"
        assert app.inline_images.get() is True
        assert app.keep_headers.get() is True
        values = [value for _, value in gui_module.MODE_CHOICES]
        assert values[app.mode_combo.current()] == "no_ocr"
        root.update_idletasks()
    finally:
        root.destroy()


def test_source_mode_disables_out_entry(isolated_settings):
    saved = settings_module.load_settings()
    saved.update(out_mode="source", out_dir="")
    settings_module.save_settings(saved)

    root = tk.Tk()
    try:
        app = gui_module.PDF2MDApp(root)
        assert app.out_mode.get() == "source"
        assert str(app.out_entry.cget("state")) == "disabled"
        assert app._out_root() is None
        root.update_idletasks()
    finally:
        root.destroy()
