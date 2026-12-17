import json
import os
import sys
import time

HEARTBEAT = "/data/heartbeat"
STATE = "/data/state.json"

if not os.path.exists(HEARTBEAT) or time.time() - os.path.getmtime(HEARTBEAT) > 93600:
    sys.exit(1)

if os.path.exists(STATE):
    try:
        with open(STATE, encoding="utf-8") as handle:
            state = json.load(handle)
    except Exception:
        sys.exit(1)
    if state.get("last_status") == "error":
        sys.exit(1)

sys.exit(0)
