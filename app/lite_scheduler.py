"""Bounded lanes: history preparation never queues in front of protective exits."""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

LOG = logging.getLogger(__name__)


@dataclass
class Job:
    name: str
    call: object
    interval: float
    lane: str = "preparation"
    due: float = 0
    future: object = None
    dynamic_interval: bool = False


class Scheduler:
    def __init__(self, jobs, clock=time.monotonic):
        self.jobs, self.clock = jobs, clock
        self.stop = threading.Event()
        self.pools = {
            lane: ThreadPoolExecutor(max_workers=size, thread_name_prefix="lite-" + lane)
            for lane, size in [("risk", 2), ("preparation", 1), ("accounts", 1)]
        }

    def tick(self):
        now = self.clock()
        for lane, pool in self.pools.items():
            running = sum(j.future is not None and not j.future.done() for j in self.jobs if j.lane == lane)
            capacity = 2 if lane == "risk" else 1
            for j in sorted((j for j in self.jobs if j.lane == lane), key=lambda j: j.due):
                if j.future is not None and j.future.done():
                    try:
                        result = j.future.result()
                        if j.dynamic_interval:
                            j.interval = max(1, float(result))
                            j.due = self.clock() + j.interval
                    except Exception:
                        LOG.exception("Lite job failed: %s", j.name)
                    j.future = None
                if running >= capacity:
                    break
                if j.future is None and j.due <= now:
                    j.due = now + j.interval
                    j.future = pool.submit(j.call)
                    running += 1

    def run(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(0.5)

    def close(self):
        self.stop.set()
        for pool in self.pools.values():
            pool.shutdown(wait=True, cancel_futures=True)
