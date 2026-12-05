"""命令行入口。

    pdf2md                 # 打开界面（无参数时的默认行为）
    pdf2md --engine-check  # 只探测引擎
    pdf2md --convert a.pdf [b.pdf] --out 输出目录 --mode fast   # 不开界面直接转

打包成 windowed exe 后没有控制台，命令行模式仍然可用（输出到父终端）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import APP_NAME, __version__


def _install_engine(target: str | None, fresh: bool = False) -> int:
    """准备引擎：uv → Python（缺了就装）→ 独立环境 → marker-pdf。"""
    from . import runlog
    from .bootstrap import install_engine
    from .settings import data_dir, log_file

    runlog.configure(log_file("engine"))

    dest = Path(target).expanduser() if target else data_dir() / "engine"
    print(f"目标目录：{dest}")

    def on_log(line: str) -> None:
        print(f"  {line}", flush=True)

    def on_progress(stage: str, pct: int, total: int) -> None:
        if total:
            print(f"\r  {stage} {pct}%   ", end="", flush=True)

    ok = install_engine(dest, on_log=on_log, on_progress=on_progress, fresh=fresh)
    print()
    log_path = runlog.current_path()
    if log_path:
        print(f"日志：{log_path}")
    if ok:
        print(f"引擎已就绪：{dest / 'Scripts' / 'python.exe'}")
        print("识别模型会在第一次转换时下载（快速模式约 110 MB）。")
        return 0
    print("引擎准备失败，看上面的日志", file=sys.stderr)
    return 1


def _install_llama() -> int:
    """一键装齐均衡模式：llama-server + Surya 模型（不需要界面）。"""
    from . import runlog
    from .llama import install_balanced_stack
    from .settings import llama_dir, log_file, model_dir

    runlog.configure(log_file("engine"))
    print(f"llama-server 目录：{llama_dir()}")
    print(f"模型目录：{model_dir()}")

    def on_progress(stage: str, pct: int, total: int) -> None:
        if total:
            print(f"\r  {stage} {pct}%   ", end="", flush=True)

    exe, models_ok = install_balanced_stack(
        on_log=lambda line: print(f"  {line}", flush=True), on_progress=on_progress)
    print()
    if exe:
        print(f"llama-server 已就绪：{exe}")
    if exe and models_ok:
        print("Surya 模型已就绪，均衡/精准模式可以直接用。")
        return 0
    if exe:
        print("llama-server 好了，但模型没下完（看上面的日志，重跑会续传）。", file=sys.stderr)
    else:
        print("llama-server 安装失败，看上面的日志", file=sys.stderr)
    return 1


def _llama_check(configured: str | None = None) -> int:
    """只看 llama-server（均衡/精准模式用），不碰引擎。"""
    from .engine import find_llama_server
    from .llama import installed_llama_version, surya_model_paths

    found = find_llama_server(configured)
    if found:
        version = installed_llama_version() if found.name == "llama-server.exe" else None
        print(f"llama-server：{found}")
        if version:
            print(f"版本：{version}")
        models = surya_model_paths()
        if models:
            print(f"模型：{models[0]}")
            print("均衡/精准模式可用。")
        else:
            print("模型：还没有（PDF2MD.exe --install-llama 会一起下载）")
            print("llama-server 可用，转换时会尝试联网下模型。")
        return 0
    print("没有找到 llama-server（均衡/精准模式需要它；快速/无 OCR 模式不需要）。")
    print("  一键安装：PDF2MD.exe --install-llama（或在“引擎设置”里点“一键安装”）")
    print("  手动装法：https://github.com/ggml-org/llama.cpp/releases 下载 llama-*-bin-win-cpu-x64.zip，")
    print("          解压后在“引擎设置”里填 llama-server.exe 的路径，或设环境变量")
    print("          PDF2MD_LLAMA_SERVER=<路径>")
    return 1


def _engine_check(engine_python: str | None) -> int:
    from .engine import discover_engine, find_llama_server

    engine = discover_engine(engine_python)
    llama = find_llama_server()
    if engine is None:
        print("没有找到可用的 marker 引擎。")
        print("可以在这台机器上装一个：uv venv \"%USERPROFILE%\\marker-env\" --python 3.12")
        print("  uv pip install --python \"%USERPROFILE%\\marker-env\\Scripts\\python.exe\" marker-pdf")
        if llama:
            print(f"llama-server：{llama}（已找到，但引擎还没有）")
        return 1
    print(f"引擎：{engine.label}")
    print(f"解释器：{engine.python}")
    print(f"环境目录：{engine.marker_home}")
    print(f"llama-server：{llama if llama else '没有（均衡/精准模式不可用，快速/无 OCR 不受影响）'}")
    return 0


def _convert(paths: list[str], out: str | None, mode: str, pages: str,
             engine_python: str | None, no_images: bool) -> int:
    from . import md2html
    from .engine import ConversionJob, discover_engine
    from .text import pages_to_marker, parse_page_spec

    engine = discover_engine(engine_python)
    if engine is None:
        print("没有找到可用的 marker 引擎（先用 --engine-check 看看）。", file=sys.stderr)
        return 1
    print(f"引擎：{engine.label}")

    try:
        page_list = pages_to_marker(parse_page_spec(pages))
    except ValueError as exc:
        print(f"页码范围有问题：{exc}", file=sys.stderr)
        return 2

    out_root = Path(out) if out else None
    failures = 0
    for raw in paths:
        source = Path(raw).expanduser()
        if not source.is_file():
            print(f"跳过（不存在）：{source}", file=sys.stderr)
            failures += 1
            continue
        target_root = out_root or source.parent
        state = {"step": -1}

        def on_event(event: dict, state=state) -> None:
            kind = event.get("event")
            if kind == "status":
                print(f"   {event.get('message', '')}")
            elif kind == "progress":
                total = int(event.get("total") or 0)
                if not total:
                    return
                step = int(int(event.get("n") or 0) * 10 / total)
                if step > state["step"]:
                    state["step"] = step
                    print(f"   {event.get('desc', '')} {int(event.get('n') or 0)}/{total}")

        job = ConversionJob(
            engine, source, target_root, mode=mode, pages=page_list,
            no_images=no_images, on_event=on_event,
            on_log=lambda line: print(f"\n   · {line}", end="", flush=True),
        )
        print(f"\n→ {source.name}")
        code = job.run()
        print()
        if code != 0 or job.error:
            failures += 1
            print(f"   失败：{job.error or f'退出码 {code}'}")
            continue
        folder = job.outputs[0].parent if job.outputs else job.out_dir
        md_files = sorted(folder.glob("*.md"))
        print(f"   完成 → {folder}")
        if md_files:
            text = md_files[0].read_text(encoding="utf-8", errors="replace")
            html_path = folder / f"{source.stem}.html"
            html_path.write_text(
                md2html.render_html(
                    text, title=source.stem, md_dir=folder,
                    footer=f"由 {APP_NAME} + marker 转换 · 源文件：{source.name}",
                ),
                encoding="utf-8",
            )
            print(f"   Markdown：{md_files[0].name}   HTML：{html_path.name}")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pdf2md", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--selftest", action="store_true", help="建好界面立刻退出，用于打包自检")
    parser.add_argument("--engine-check", action="store_true", help="探测 marker 引擎")
    parser.add_argument("--llama-check", action="store_true",
                        help="探测 llama-server（均衡/精准模式才需要）")
    parser.add_argument("--install-llama", action="store_true",
                        help="一键下载并安装 llama-server（联网约 25 MB）")
    parser.add_argument("--install-engine", action="store_true",
                        help="准备转换引擎：自动装 uv / Python / marker-pdf（联网）")
    parser.add_argument("--engine-dir", metavar="DIR", help="--install-engine 的安装目录")
    parser.add_argument("--rebuild", action="store_true",
                        help="配合 --install-engine：清空引擎目录后重装")
    parser.add_argument("--bootstrap-debug", action="store_true",
                        help="打印自举环境诊断信息（uv / Python 查找情况）")
    parser.add_argument("--engine", metavar="PYTHON", help="指定引擎的 python.exe")
    parser.add_argument("--convert", nargs="+", metavar="PDF", help="不开界面，直接转换")
    parser.add_argument("--out", metavar="DIR", help="--convert 的输出根目录")
    parser.add_argument("--mode", default="fast", choices=["fast", "no_ocr", "balanced"],
                        help="转换模式，默认 fast")
    parser.add_argument("--pages", default="", help="页码范围，如 1-5,8")
    parser.add_argument("--no-images", action="store_true", help="不提取图片")
    args = parser.parse_args(argv)

    if args.bootstrap_debug:
        from .bootstrap import debug_report

        for line in debug_report():
            print(line)
        return 0
    if args.install_engine:
        return _install_engine(args.engine_dir, fresh=args.rebuild)
    if args.engine_check:
        return _engine_check(args.engine)
    if args.llama_check:
        return _llama_check()
    if args.install_llama:
        return _install_llama()
    if args.convert:
        return _convert(args.convert, args.out, args.mode, args.pages, args.engine, args.no_images)

    from . import gui

    if args.selftest:
        return gui.selftest()
    return gui.run()


if __name__ == "__main__":
    raise SystemExit(main())
