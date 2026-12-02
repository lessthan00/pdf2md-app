
import sys
print("Traceback (most recent call last):", file=sys.stderr)
print("Exception: boom", file=sys.stderr)
sys.exit(1)
