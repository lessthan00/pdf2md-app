
import json, os, sys
args = sys.argv
out_dir = args[args.index("--out-dir") + 1]
def emit(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)
emit(event="status", message="假装在转换")
emit(event="progress", desc="版面分析", n=1, total=3)
emit(event="log", line="一行日志")
os.makedirs(out_dir, exist_ok=True)
target = os.path.join(out_dir, "demo.md")
open(target, "w", encoding="utf-8").write("# demo")
emit(event="done", outputs=[target], page_count=2, elapsed=0.4)
