"""让 tests/ 里的用例能 import pdf2md（工程根进 sys.path）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if sys.platform == "win32":  # pragma: no cover - 只在 Windows 生效
    # os.mkdir 的 mode 在 Windows 上按文档应当被忽略，但 Python 3.12+ 会把它
    # 翻译成目录 ACL：pytest 的 tmp_path 用 mode=0o700 建目录，在开了“受控
    # 文件夹访问”/受限沙箱的机器上会建出连自己都读不了的目录（WinError 5）。
    # 这里按文档语义显式忽略 mode，让测试能在这种机器上跑。
    _real_mkdir = os.mkdir

    def _mkdir_without_mode(path, mode=0o777, *args, **kwargs):
        return _real_mkdir(path, *args, **kwargs)

    os.mkdir = _mkdir_without_mode
