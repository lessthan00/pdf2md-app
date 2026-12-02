"""一键打包：源码 → onedir（PyInstaller）→ 安装包（NSIS）。

用法：
    python scripts/build.py            # exe 目录 + 安装包
    python scripts/build.py --exe      # 只打 exe 目录
    python scripts/build.py --setup    # 只打安装包（要求 dist 里已有 exe 目录）
    python scripts/build.py --onefile  # 可选：单文件 exe（启动时要解压到临时目录）

为什么默认 onedir：onefile 每次启动都要把 12 MB 解压到 %TEMP%，在受限/被
杀软盯上的机器上容易失败（"Could not create temporary directory!"），而
onedir 装进安装目录后启动更快、也没有临时目录权限问题。安装包用 NSIS 的
LZMA 压缩，体积和单文件差不多。

约定：开发依赖装在 .venv-build（uv venv，Python 3.12），不进安装包。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_PY = ROOT / ".venv-build" / "Scripts" / "python.exe"
DIST = ROOT / "dist"
APP_DIR = DIST / "PDF2MD"
EXE = APP_DIR / "PDF2MD.exe"
VERSION = "2.1.0"

COMMON_ARGS = [
    "--noconfirm", "--clean", "--windowed",
    "--name", "PDF2MD",
    "--icon", str(ROOT / "pdf2md.ico"),
    "--version-file", str(ROOT / "packaging" / "version_info.txt"),
    "--add-data", f"{ROOT / 'worker'};worker",
    "--add-data", f"{ROOT / 'pdf2md.ico'};.",
    "--paths", str(ROOT),
    "--workpath", str(ROOT / "build"),
    "--specpath", str(ROOT / "packaging"),
    # 这些都不会被导入，显式排掉能省几 MB
    "--exclude-module", "numpy",
    "--exclude-module", "pandas",
    "--exclude-module", "PIL",
    "--exclude-module", "pytest",
    str(ROOT / "packaging" / "launcher.py"),
]


def run(args: list[str], cwd: Path = ROOT, env: dict | None = None) -> int:
    print("+", " ".join(str(a) for a in args), flush=True)
    return subprocess.call([str(a) for a in args], cwd=str(cwd), env=env)


def ensure_build_env() -> bool:
    if not BUILD_PY.is_file():
        print(
            "缺少打包环境：\n  uv venv .venv-build --python 3.12\n"
            "  uv pip install --python .venv-build/Scripts/python.exe pyinstaller",
            file=sys.stderr,
        )
        return False
    return True


def build_exe(onefile: bool = False) -> int:
    if not ensure_build_env():
        return 2
    DIST.mkdir(parents=True, exist_ok=True)
    (ROOT / "build").mkdir(exist_ok=True)

    args = [str(BUILD_PY), "-m", "PyInstaller", "--onefile" if onefile else "--onedir"]
    args += COMMON_ARGS + ["--distpath", str(DIST)]
    code = run(args)
    if code != 0:
        return code

    if onefile:
        exe = DIST / "PDF2MD.exe"
        if not exe.is_file():
            print("打包结束但没找到 exe", file=sys.stderr)
            return 1
        print(f"\n单文件 exe：{exe}  ({exe.stat().st_size / 1024 / 1024:.1f} MB)")
        return 0

    if not EXE.is_file():
        print("打包结束但没找到 exe", file=sys.stderr)
        return 1
    size = sum(p.stat().st_size for p in APP_DIR.rglob("*") if p.is_file())
    print(f"\nexe 目录：{APP_DIR}  ({size / 1024 / 1024:.1f} MB)")
    return 0


def find_makensis() -> str | None:
    candidate = shutil.which("makensis")
    if candidate:
        return candidate
    for path in (
        Path(r"C:\Program Files (x86)\NSIS\makensis.exe"),
        Path(r"C:\Program Files\NSIS\makensis.exe"),
    ):
        if path.is_file():
            return str(path)
    return None


def build_installer() -> int:
    makensis = find_makensis()
    if not makensis:
        print("没找到 NSIS（makensis.exe）。装一个 NSIS 3 再来。", file=sys.stderr)
        return 2
    if not EXE.is_file():
        print("dist 里没有 PDF2MD 目录，先打 exe。", file=sys.stderr)
        return 2
    # NSIS 会往 %TEMP% 里 mmap 几十 MB；某些受限环境（或系统 TEMP 被改过）会失败，
    # 固定用工程内的临时目录更稳。
    temp_dir = ROOT / ".tmp" / "nsis-temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TMP"] = env["TEMP"] = str(temp_dir)
    code = run([makensis, "/V2", str(ROOT / "installer" / "pdf2md.nsi")], env=env)
    if code != 0:
        return code
    setup = DIST / f"PDF2MD-Setup-{VERSION}.exe"
    if setup.is_file():
        print(f"\n安装包：{setup}  ({setup.stat().st_size / 1024 / 1024:.1f} MB)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 PDF2MD")
    parser.add_argument("--exe", action="store_true", help="只打 exe")
    parser.add_argument("--setup", action="store_true", help="只打 NSIS 安装包")
    parser.add_argument("--onefile", action="store_true", help="打单文件 exe（可选）")
    args = parser.parse_args()

    if args.exe:
        return build_exe(args.onefile)
    if args.setup:
        return build_installer()
    code = build_exe(args.onefile)
    if code != 0:
        return code
    return build_installer()


if __name__ == "__main__":
    raise SystemExit(main())
