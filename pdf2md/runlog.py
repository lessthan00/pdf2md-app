"""运行日志：把安装/转换过程写成文件，方便用户反馈时直接发过来。

每条带时间戳和相对开始的秒数，方便看"哪一步慢"。日志同时可以推到界面回调。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, TextIO

_lock = threading.Lock()
_file: TextIO | None = None
_path: Path | None = None
_started = time.time()


def configure(path: Path | str, append: bool = False) -> Path | None:
    """开始写日志；返回实际路径。写不进去就只保留回调输出。"""
    global _file, _path, _started
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _file = open(target, "a" if append else "w", encoding="utf-8", errors="replace")
        _path = target
        _started = time.time()
        write("==== PDF2MD 启动 ====")
        return target
    except OSError:
        _file = None
        _path = None
        return None


def current_path() -> Path | None:
    return _path


def write(line: str, prefix: str = "") -> None:
    """写一行；同时负责时间戳。没有配置文件时静默。"""
    text = (prefix + line).rstrip()
    if not text:
        return
    stamp = f"[{time.strftime('%H:%M:%S')} +{time.time() - _started:6.1f}s] "
    with _lock:
        handle = _file
        if handle is None:
            return
        try:
            handle.write(stamp + text + "\n")
            handle.flush()
        except (OSError, ValueError):
            pass


def make_callback(callback: Callable[[str], None] | None = None) -> Callable[[str], None]:
    """返回一个回调：既写文件又转给界面。"""

    def emit(line: str) -> None:
        write(line)
        if callback:
            callback(line)

    return emit


def close() -> None:
    global _file
    with _lock:
        if _file is not None:
            try:
                _file.close()
            except OSError:
                pass
            _file = None
