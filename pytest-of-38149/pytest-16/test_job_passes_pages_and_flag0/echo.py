
import json, sys
args = sys.argv
out_dir = args[args.index("--out-dir") + 1]
def emit(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)
emit(event="log", line="ARGS=" + "|".join(args[1:]))
emit(event="done", outputs=[], page_count=0, elapsed=0.1)
