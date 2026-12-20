"""Runs inside the isolated installed interpreter. No checkout dependencies."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import yodel as y

from yodel.oracle import assert_run
from yodel.registry import fixture
from yodel.replay import replay, seal, write
from yodel.simulation import registry, simulate, Controller, record


def require(ok, why):
    if not ok:
        raise ValueError(why)


def normalize(run):
    return [
        dict(
            event=e["event"],
            at=e["at"],
            node=e["node"],
            objective=e["objective"],
            state=e["state"],
            verdict=e["decision"]["verdict"],
            selected=e["selected"],
            commitment=e["commitment"] if e["objective"] == "ACHIEVED" else None,
            counters=e["counters"],
            message=e["message"],
            payment=e.get("payment"),
            nextStep=e["nextStep"],
            corrects=e.get("corrects"),
            reasons=e["decision"]["reasons"],
            approvals=e["decision"]["approvals"],
            costs=e["decision"]["costs"],
        )
        for e in run["events"]
    ]


def schedules():
    cases = registry()
    plans = {
        case + "." + v: (case, v, "")
        for case, e in cases.items()
        for v in e["variants"]
    }
    expected = y.decode(fixture(y.ROOT / "playground", "expected.json"))
    require(plans.keys() == expected.keys(), "VARIANT_MANIFEST")
    shared = y.decode(fixture(y.ROOT / "playground", "shared.json"))
    for sid, variants in shared.items():
        for k in ("DIN01", "BUY01", "RET01"):
            for v in variants:
                plans[f"{sid}.{k}.{v}"] = (k, "base", v)
    return plans


def shared_run(case, variant, scenario, seed):
    entry = registry()[case]
    c = Controller(entry["name"], entry["variants"][variant], seed)
    c.inject(scenario)
    if scenario in {"first", "reverse"}:
        order = ["heartbeat", "progress"]
        if scenario == "reverse":
            order.reverse()
        for kind in order:
            require(c.signal(kind, kind, 0) and not c.signal(kind, kind, 0), "ORDER")
        require(list(c.signals) == order, "ORDER")
    c.run()
    run = record(c, case, variant, seed, entry)
    final = run["events"][-1]
    require(
        final["objective"]
        == {"revoke": "PENDING", "admitted": "PENDING", "cancel": "CANCELLED"}.get(
            scenario, "ACHIEVED"
        ),
        "OBJECTIVE",
    )
    require(
        final["counters"]["activeHolds"] == 0
        and final["counters"]["secondGrants"] == 0,
        "HOLD",
    )
    require(
        sum(x["kind"] == "call" for x in run["adapter"])
        == int(scenario not in {"revoke", "admitted"}),
        "ATTEMPT",
    )
    return run


def controls(run):
    observed = {}
    for name, field in [
        ("checkpoint", "events"),
        ("count", "events"),
        ("lock", "lock"),
        ("variant", "variant"),
        ("effect", "adapter"),
    ]:
        bad = deepcopy(run)
        if name == "checkpoint":
            bad[field].pop()
        if name == "count":
            bad[field][-1]["counters"]["settlements"] += 1
        if name in {"lock", "variant"}:
            bad[field] = "missing"
        if name == "effect":
            bad[field].append(dict(kind="accepted"))
        try:
            replay(seal(bad))
        except (ValueError, KeyError, IndexError) as exc:
            reasons = {
                "checkpoint": ("INCOMPLETE_REPLAY seal", "DIVERGENCE adapter"),
                "count": ("PROJECTION",),
                "lock": ("INCOMPLETE_REPLAY bundle",),
                "variant": (".missing",),
                "effect": ("DIVERGENCE adapter",),
            }
            require(
                any(reason in str(exc) for reason in reasons[name]),
                "WRONG_WITNESS " + name,
            )
            observed[name] = str(exc)
        else:
            raise ValueError("MISSED " + name)
        require(replay(seal(run)) == run, "REPAIR")
    return observed


def main():
    from yodel import cli  # noqa: F401 - install the offline I/O guard

    root = Path.cwd() / "results"
    seed = int(sys.argv[1])
    require(y.ROOT.name == "_assets" and y.ROOT.is_relative_to(Path.cwd()), "INSTALL")
    for key, (case, variant, scenario) in schedules().items():
        try:
            if scenario:
                run = shared_run(case, variant, scenario, seed)
            else:
                run = simulate(case, variant, seed)
                assert_run(run)
                require(run == replay(seal(run)), "REPLAY")
            if scenario == "controls":
                write(
                    root / key / "negative.json",
                    controls(simulate(case, variant, seed)),
                )
            write(
                root / key / "trace.json",
                dict(
                    profile="Simulation",
                    events=run["events"],
                    adapter=run["adapter"],
                    program=run["program"],
                    lock=run["lock"],
                    fixture=run["fixture"],
                    refs=run["refs"],
                    order=run["path"],
                    normalized=normalize(run),
                ),
            )
        except Exception as exc:
            raise ValueError(f"{key} {exc}") from exc
    print(json.dumps(list(schedules())))


if __name__ == "__main__":
    main()
