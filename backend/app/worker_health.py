import time
from pathlib import Path
value=float(Path("/run/polygraph/worker-health").read_text())
if not 0 <= time.monotonic()-value < 360:
    raise SystemExit(1)
