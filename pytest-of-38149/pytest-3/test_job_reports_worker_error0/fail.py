
import json, sys
def emit(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)
emit(event="error", message="模型没下载完")
sys.exit(2)
