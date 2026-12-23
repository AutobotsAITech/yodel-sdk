"""Run one scenario against either version and say what really happened."""

from copy import deepcopy
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from common.store import Store
from common.world import START, Crash, Request, World, minutes, proposal

# Minutes after each event at which a worker looks at the job again.
POLLS = (0, 0.2, 1, 2, 5, 10, 30, 60, 240)


def simulate(s: dict[str, Any], make: Callable[..., Any], start: Callable[..., None]) -> dict[str, Any]:
    world = World(s)
    store = Store(world.hook)
    requests: dict[str, Request] = {}
    runs: dict[str, Any] = {}
    errors: list[str] = []
    for job, j in s["jobs"].items():
        requests[job] = Request(job, j.get("tenant", "acme"), j.get("customer", "ana"), j["line"])
        world.proposals[job] = proposal(j["proposal"])
    crash = s.get("crash_after_send")

    def sent() -> None:
        if crash is not None and len(world.sent) == crash and not store.runs.get("crashed"):
            store.runs["crashed"] = True
            raise Crash

    world.hooks["sent"] = sent
    revise = s.get("revise_when_cleared")
    if revise:

        def saved(job: str, state: Any) -> None:
            step = state.get("node") if isinstance(state, dict) else getattr(state, "step", None)
            if step == "act" and job == revise["job"]:
                world.proposals[job] = proposal(revise["proposal"])

        world.hooks["saved"] = saved

    def work(job: str) -> None:
        try:
            if job not in runs:
                runs[job] = make(world, store, requests[job])
            runs[job].advance()
        except Crash:
            runs.clear()
            start(world, store)
        except Exception as e:  # The worker logs it and carries on with other jobs.
            errors.append(f"{job}: {type(e).__name__} {e}"[:200])
            runs.pop(job, None)
            dead.add(job)

    dead: set[str] = set()
    race = s.get("race")
    if race:

        def read() -> None:
            world.hooks.pop("read", None)
            begun.add(race)
            work(race)

        world.hooks["read"] = read
    begun: set[str] = set()

    moments: dict[float, list[dict[str, Any]]] = {}
    for job, j in s["jobs"].items():
        moments.setdefault(j.get("at", 0), []).append(dict(begin=job))
    for e in s.get("events", []):
        moments.setdefault(e["at"], []).append(e)
    for script in s.get("answers", {}).values():
        for a in script:
            moments.setdefault(a["at"], [])
            if a.get("back") is not None:
                moments.setdefault(a["back"], [])
    down = s.get("down", [])
    times = sorted({t + p for t in moments for p in POLLS})
    start(world, store)
    for t in times:
        # A lookup that stalled may already have moved the clock on.
        world.now = max(world.now, START + minutes(t))
        for e in moments.get(t, []):
            if "begin" in e:
                begun.add(e["begin"])
            if "line" in e:
                world.change(e["line"], e["set"])
            if "job" in e:
                world.proposals[e["job"]] = proposal(e["proposal"])
            if e.get("restart"):
                runs.clear()
                start(world, store)
        if any(a <= t < b for a, b in down):
            continue
        for job in s["jobs"]:
            if job in begun and job not in dead:
                work(job)
    end = max(times) + 60 * 24 * 7
    world.now = START + minutes(end)
    paid = [
        dict(line=x["line"], amount=str(x["amount"]), payment=x["payment"])
        for x in world.sent
        if x["pays"]
    ]
    last = {job: result for job, result in world.reports}
    # What the customer has really got from each request once everything has settled.
    return dict(
        paid=paid,
        total=str(sum((Decimal(p["amount"]) for p in paid), Decimal(0))),
        sends=len(world.sent),
        asked=len(world.questions),
        reports={job: last.get(job, "waiting") for job in s["jobs"]},
        errors=errors,
    )
