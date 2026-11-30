"""Single bounded cleanup worker. Dependency outage fails readiness, retries bounded."""
import signal
import threading
import time
import sys
import os
from .config import storage
from .data.jobs import Jobs

stop=threading.Event()
def shutdown(*_): stop.set()

def main():
    signal.signal(signal.SIGTERM,shutdown)
    signal.signal(signal.SIGINT,shutdown)
    manager=storage()
    jobs=Jobs(manager)
    startup=True
    next_cleanup=0
    while not stop.is_set():
        try:
            from .storage.maintenance import active
            maintenance=active(manager.paths.identity)
            if not maintenance and time.monotonic()>=next_cleanup:
                result=manager.cleanup(startup=startup)
                startup=False
                next_cleanup=time.monotonic()+300
                if result["errors"]: print("cleanup: errors",result["errors"],flush=True)
            worked=False if maintenance else jobs.tick()
            # tmpfs health state, bounded and atomic; no business or secret data.
            with open("/run/polygraph/worker-health.new","w") as f:
                f.write(str(time.monotonic()))
            os.replace("/run/polygraph/worker-health.new","/run/polygraph/worker-health")
            stop.wait(0.5 if worked else 2)
        except Exception as exc:
            print("cleanup unavailable:",type(exc).__name__,flush=True)
            stop.wait(15)

if __name__=="__main__":
    main()
