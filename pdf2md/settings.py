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
    "engine_dir": "",
    # 均衡/精准模式用的 llama-server（可选；快速/无 OCR 模式不需要）
    "llama_server": "",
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


def probe_writable(path: Path) -> bool:
    """目录能不能用：建目录、建文件、删文件、删目录都要过。

    Windows 上有些 ACL 允许建文件但不允许建子目录，只测文件会误判。
    """
    probe_dir = path / ".pdf2md-probe"
    probe_file = probe_dir / "t.bin"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe_dir.mkdir(exist_ok=True)
        probe_file.write_bytes(b"x")
        probe_file.unlink()
        probe_dir.rmdir()
        return True
    except OSError:
        return False


def data_dir() -> Path:
    """设置和日志放哪。

    只在"用户目录"里选，**不退化到 %TEMP%**：引擎和模型加起来 600 MB 起步，
    临时目录会被清理，装进去等于白装。都不可写就返回首选路径，让写操作
    显式失败（save_settings 会返回 False）。
    """
    if is_portable():
        portable = app_root() / "data"
        if probe_writable(portable):
            return portable
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    preferred = Path(local) / APP_DIR_NAME if local else Path.home() / f".{APP_DIR_NAME.lower()}"
    for candidate in (preferred, Path.home() / f".{APP_DIR_NAME.lower()}"):
        if probe_writable(candidate):
            return candidate
    return preferred


def engine_dir(settings: dict | None = None) -> Path:
    """引擎装在哪：设置里可改，默认跟着数据目录。"""
    configured = (settings or {}).get("engine_dir") or ""
    if configured:
        return Path(configured).expanduser()
    if is_portable():
        return app_root() / "data" / "engine"
    return data_dir() / "engine"


def llama_dir() -> Path:
    """llama-server 装在哪：数据目录下的 bin（和引擎发现链里的位置一致）。"""
    return data_dir() / "bin"


def model_dir() -> Path:
    """Surya VLM 的 GGUF 模型放哪（均衡/精准模式用）。"""
    return data_dir() / "models"


def surya_model_files() -> tuple[Path, Path] | None:
    """本地有没有下好的 Surya 模型（只查存在性，完整性由 llama.py 校验）。"""
    model = model_dir() / "surya-2.5.gguf"
    mmproj = model_dir() / "surya-2.5-mmproj.gguf"
    if model.is_file() and mmproj.is_file():
        return model, mmproj
    return None


def log_dir() -> Path:
    path = data_dir() / "logs"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return data_dir()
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
