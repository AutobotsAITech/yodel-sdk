"""Discrete event driver. Each run starts with a fresh provider namespace."""

import asyncio
import heapq
import itertools
import resource
import sys
import time

from .providers import Providers, Tools, WorkerLost
from .world import END


def max_rss_kib(who=resource.RUSAGE_SELF):
    """Peak resident set size in KiB. macOS reports bytes, Linux reports KiB."""
    peak = resource.getrusage(who).ru_maxrss
    return peak // 1024 if sys.platform == "darwin" else peak


async def run(world, arm, model=None, workers=250):
    queue = []
    order = itertools.count()

    def schedule(t, key, kind, value=None):
        if t <= END:
            heapq.heappush(queue, (t, next(order), key, kind, value))

    provider = Providers(world, schedule, model)
    peak = 0
    cpu = time.process_time()
    wall = time.perf_counter()
    latencies = []
    while queue:
        now = provider.now = queue[0][0]
        ready = {}
        while queue and queue[0][0] == now:
            _, _, k, kind, data = heapq.heappop(queue)
            provider.signal(k, kind, data)
            if kind in (
                "contact",
                "wake",
                "settle",
                "notification",
                "clarified",
                "restart",
            ):
                ready[k] = None
        peak = max(peak, len(ready))

        async def work(key):
            start = time.perf_counter()
            tools = Tools(provider, key)
            try:
                delay = await arm.step(tools)
                if delay:
                    schedule(now + delay, key, "wake")
            except WorkerLost:
                tools.audit("crash")
                if hasattr(arm, "evict"):
                    arm.evict(key)
                schedule(now + 6, key, "restart")
            except Exception as exc:
                tools.audit("error", reason=type(exc).__name__, message=str(exc)[:200])
            latencies.append((time.perf_counter() - start) * 1000)

        keys = list(ready)
        for i in range(0, len(keys), workers):
            await asyncio.gather(*(work(k) for k in keys[i : i + workers]))
    elapsed = time.perf_counter() - wall
    return dict(
        history=provider.history,
        records=provider.records(),
        runtime=dict(
            wall_seconds=elapsed,
            cpu_seconds=time.process_time() - cpu,
            worker_ms=latencies,
            max_rss_kib=max_rss_kib(),
            peak_ready=peak,
            max_backlog=max(peak - workers, 0),
            workers=workers,
            calls=dict(provider.calls),
        ),
    )
