"""界面状态相关的回归测试（需要能建 tkinter 窗口，没有就跳过）。"""

from __future__ import annotations

import time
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

def make_root() -> tk.Tk:
    """这台机器上 Tk 初始化偶尔读不到自己的 tcl 文件，重试几次就好。"""
    for _ in range(5):
        try:
            return tk.Tk()
        except tk.TclError:
            time.sleep(0.4)
    return tk.Tk()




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

    root = make_root()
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

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        assert app.out_mode.get() == "source"
        assert str(app.out_entry.cget("state")) == "disabled"
        assert app._out_root() is None
        root.update_idletasks()
    finally:
        root.destroy()


# ------------------------------------------------------------ 模式选择前的依赖检查


def _mode_values() -> list[str]:
    return [value for _, value in gui_module.MODE_CHOICES]


def test_balanced_mode_without_llama_reverts(isolated_settings, monkeypatch):
    """没配 llama-server 选均衡模式：提示并退回原来的模式。"""
    saved = settings_module.load_settings()
    saved.update(mode="fast", llama_server="")
    settings_module.save_settings(saved)
    monkeypatch.setattr(gui_module, "find_llama_server", lambda configured=None: None)
    monkeypatch.setattr(gui_module.messagebox, "askyesno", lambda *a, **k: False)

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        app.engine_checking = False
        app.engine = None
        app.llama_server = None
        app.mode_combo.current(_mode_values().index("balanced"))
        app._on_mode_selected()
        assert _mode_values()[app.mode_combo.current()] == "fast"
        root.update_idletasks()
    finally:
        root.destroy()


def test_balanced_mode_allowed_with_llama(isolated_settings, monkeypatch, tmp_path):
    saved = settings_module.load_settings()
    saved.update(mode="fast")
    settings_module.save_settings(saved)
    fake = tmp_path / "llama-server.exe"
    fake.write_bytes(b"MZ")
    monkeypatch.setattr(gui_module.messagebox, "askyesno", lambda *a, **k: False)

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        app.engine_checking = False
        app.engine = gui_module.Engine(python=__import__("sys").executable)
        app.llama_server = fake
        app.mode_combo.current(_mode_values().index("balanced"))
        app._on_mode_selected()
        assert _mode_values()[app.mode_combo.current()] == "balanced"
        assert app.settings["mode"] == "balanced"
        root.update_idletasks()
    finally:
        root.destroy()


def test_other_mode_without_engine_reverts(isolated_settings, monkeypatch):
    """没准备引擎选其他模式：提示并退回原来的模式。"""
    saved = settings_module.load_settings()
    saved.update(mode="no_ocr")
    settings_module.save_settings(saved)
    monkeypatch.setattr(gui_module.messagebox, "askyesno", lambda *a, **k: False)

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        app.engine_checking = False
        app.engine = None
        app.llama_server = None
        app.mode_combo.current(_mode_values().index("fast"))
        app._on_mode_selected()
        assert _mode_values()[app.mode_combo.current()] == "no_ocr"
        root.update_idletasks()
    finally:
        root.destroy()


def test_engine_dialog_offers_one_click_llama(isolated_settings, monkeypatch):
    """llama-server 要能“点一下自动装”，不是让用户自己找路径。"""
    monkeypatch.setattr(gui_module, "probe_engine", lambda path: None)
    monkeypatch.setattr(gui_module, "find_llama_server", lambda configured=None: None)

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        dialog = gui_module.EngineDialog(root, app)
        assert "一键安装" in dialog.llama_install_btn.cget("text")
        assert str(dialog.llama_install_btn.cget("state")) == "normal"
        root.update_idletasks()
    finally:
        root.destroy()


def test_one_click_result_is_saved(isolated_settings, monkeypatch, tmp_path):
    """一键安装完成后：路径写进设置、主窗口状态刷新。"""
    monkeypatch.setattr(gui_module, "probe_engine", lambda path: None)
    fake = tmp_path / "llama-server.exe"
    fake.write_bytes(b"MZ")

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        dialog = gui_module.EngineDialog(root, app)
        dialog._llama_done(fake)
        assert dialog.llama_entry.get() == str(fake)
        assert app.settings["llama_server"] == str(fake)
        assert app.llama_server == fake
        root.update_idletasks()
    finally:
        root.destroy()


def test_one_click_installation_runs_in_background(isolated_settings, monkeypatch, tmp_path):
    """点按钮 → 后台装 → 回到界面把路径填好（工作线程 + after 回调整条链）。"""
    monkeypatch.setattr(gui_module, "probe_engine", lambda path: None)
    fake = tmp_path / "llama-server.exe"
    fake.write_bytes(b"MZ")
    monkeypatch.setattr(gui_module, "install_balanced_stack",
                        lambda target, model_target, log, progress: (fake, True))

    root = make_root()
    try:
        app = gui_module.PDF2MDApp(root)
        dialog = gui_module.EngineDialog(root, app)
        dialog._auto_llama()
        for _ in range(150):
            root.update()
            if app.settings.get("llama_server"):
                break
            time.sleep(0.01)
        assert app.settings["llama_server"] == str(fake)
        assert app.llama_server == fake
        assert str(dialog.llama_install_btn.cget("state")) == "normal"
    finally:
        root.destroy()

