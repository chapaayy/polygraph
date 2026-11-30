"""Single bounded cleanup worker. Dependency outage fails readiness, retries bounded."""
import signal
import threading
import time
import sys
import os
from .config import storage

stop=threading.Event()
def shutdown(*_): stop.set()

def main():
    signal.signal(signal.SIGTERM,shutdown)
    signal.signal(signal.SIGINT,shutdown)
    manager=storage()
    startup=True
    while not stop.is_set():
        try:
            result=manager.cleanup(startup=startup)
            startup=False
            # tmpfs health state, bounded and atomic; no business or secret data.
            with open("/run/polygraph/worker-health.new","w") as f:
                f.write(str(time.monotonic()))
            os.replace("/run/polygraph/worker-health.new","/run/polygraph/worker-health")
            if result["errors"]: print("cleanup: errors",result["errors"],flush=True)
            stop.wait(300)
        except Exception as exc:
            print("cleanup unavailable:",type(exc).__name__,flush=True)
            stop.wait(15)

if __name__=="__main__":
    main()
