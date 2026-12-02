"""runlog 的单元测试：写文件、时间戳、回调、关闭后静默。"""

from __future__ import annotations

from pdf2md import runlog


def test_write_and_read(tmp_path):
    path = tmp_path / "run.log"
    assert runlog.configure(path) == path
    runlog.write("hello")
    runlog.close()
    content = path.read_text(encoding="utf-8")
    assert "hello" in content
    assert "PDF2MD 启动" in content
    assert content.count("[") >= 2  # 时间戳


def test_callback_gets_lines(tmp_path):
    runlog.configure(tmp_path / "a.log")
    seen: list[str] = []
    emit = runlog.make_callback(seen.append)
    emit("line-1")
    emit("line-2")
    runlog.close()
    assert seen == ["line-1", "line-2"]
    assert "line-1" in (tmp_path / "a.log").read_text(encoding="utf-8")


def test_write_without_configure_is_silent():
    runlog.close()
    runlog.write("nobody listens")


def test_configure_unwritable_dir_returns_none(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    assert runlog.configure(blocked / "run.log") is None
    runlog.write("still fine")
    runlog.close()
