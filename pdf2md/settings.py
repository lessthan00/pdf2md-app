"""设置与数据目录。

两种模式：
* 常规安装：数据在 %LOCALAPPDATA%\\PDF2MD（设置、日志、自动安装的引擎）。
* 便携模式：exe 同目录放一个 `pdf2md.portable` 空文件，数据就落在 exe 旁的 data/。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

APP_DIR_NAME = "PDF2MD"
PORTABLE_MARKER = "pdf2md.portable"

DEFAULTS: dict = {
    "out_mode": "source",
    "out_dir": "",
    "pages": "",
    "mode": "fast",
    "formats": ["md", "html"],
    "extract_images": True,
    "inline_images": False,
    "keep_headers": False,
    "overwrite": "rename",
    "engine_python": "",
    "last_dir": "",
    "window": "1040x740",
}


def app_root() -> Path:
    """程序自身所在目录（打包后是 exe 目录，源码运行时是工程根）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def is_portable() -> bool:
    return (app_root() / PORTABLE_MARKER).exists()


def _usable(path: Path) -> bool:
    """目录能建、能写吗？受限环境（只读用户目录、AppContainer）里要能退到别处。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-probe"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def data_dir() -> Path:
    if is_portable():
        portable = app_root() / "data"
        if _usable(portable):
            return portable
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    candidates = [
        Path(local) / APP_DIR_NAME if local else None,
        Path.home() / f".{APP_DIR_NAME.lower()}",
        Path(tempfile.gettempdir()) / APP_DIR_NAME,
    ]
    for candidate in candidates:
        if candidate and _usable(candidate):
            return candidate
    # 实在没地方写：返回最后一个候选，后面的操作会自己报错
    fallback = Path(tempfile.gettempdir()) / APP_DIR_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def log_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> dict:
    settings = dict(DEFAULTS)
    path = settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings

    if isinstance(raw, dict):
        for key, value in raw.items():
            if key in DEFAULTS and isinstance(value, type(DEFAULTS[key])):
                settings[key] = value
            elif key in DEFAULTS and DEFAULTS[key] == "" and isinstance(value, str):
                settings[key] = value
    return settings


def save_settings(settings: dict) -> bool:
    """原子写，失败静默（设置丢了不该让程序崩）。"""
    path = settings_path()
    tmp = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix="settings.", suffix=".tmp", dir=str(path.parent))
        tmp = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(settings, handle, ensure_ascii=False, indent=2)
        tmp.replace(path)
        return True
    except OSError:
        return False
    finally:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def log_file(suffix: str = "") -> Path:
    from datetime import datetime

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"pdf2md-{stamp}{('-' + suffix) if suffix else ''}.log"
    return log_dir() / name
