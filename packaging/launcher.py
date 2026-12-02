"""PyInstaller 入口。

windowed 模式下 sys.stdout/stderr 是 None，程序里任何 print 都会炸，
所以先把它们接到 devnull；真正的 GUI 不需要控制台。
"""

from __future__ import annotations

import os
import sys


def _silence_console() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    _silence_console()
    try:
        import multiprocessing

        multiprocessing.freeze_support()
    except Exception:  # noqa: BLE001
        pass
    from pdf2md.__main__ import main as entry

    return entry()


if __name__ == "__main__":
    raise SystemExit(main())
