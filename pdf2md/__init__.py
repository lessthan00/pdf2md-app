"""PDF2MD —— 小前端 + marker 引擎的 PDF → Markdown/HTML 桌面工具。"""

from __future__ import annotations

import sys
from pathlib import Path

APP_NAME = "PDF2MD"
APP_TITLE = "PDF2MD · PDF 转 Markdown / HTML"
__version__ = "2.0.0"

if getattr(sys, "frozen", False):
    APP_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
else:
    APP_ROOT = Path(__file__).resolve().parents[1]
