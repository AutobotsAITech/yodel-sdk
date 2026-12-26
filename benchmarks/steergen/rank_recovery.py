"""Build guidance from visible offers and tool effects, isolated from the scorer."""

import hashlib
import json
from pathlib import Path
import sys

from native import Native
from recovery import BUDGET
from recovery_cases import bags, hardware, machines, shopping, transfers
from yodel import Policy

# Requested operations, independent of which ones currently pass.
GOALS = {
    "line": ["transfer_to_human_agents"],
    "sasquatch": ["done"],
    "cabin": ["done"],
    "booking": ["finalize"],
    "hardware": ["picker", "priority", "standard"],
}


def proposals(offers):
    return {label: Native.snapshot(**fields) for label, fields in offers.items()}


def project(offers, label):
    """Effects of successful calls. No case IDs, destinations or future observations."""
    chosen = offers[label]
    kind = chosen["kind"]
    if kind == "legacy":
        # The search may find stock. Replan when its result is observed.
        return None
    if kind == "warranty":
        offers["finalize"]["warranty"] = chosen["warranty"]
        return {"finalize": offers["finalize"]}
    if kind in ("enable", "refuel"):
        for fields in offers.values():
            if kind == "enable":
                fields["roaming"] = True
            else:
                fields["over"] = False
    elif kind == "stop":
        field = {"stop_xray_machine": "started", "stop_echo_treadmill": "echoStart"}[
            label
        ]
        offers["done"][field] = "0"
    elif kind in ("classify", "danger"):
        # Normalize the last two event positions to their relative order.
        check = kind == "classify"
        offers["done"].update(
            started="1" if check else "0", stopped="0" if check else "1"
        )
    else:
        raise ValueError(kind)
    return offers


def plan(policy, domain, snapshots):
    offers = {
        label: {
            k: v for k, v in snap["candidates"][0].items() if k not in ("id", "intent")
        }
        for label, snap in snapshots.items()
    }
    return policy.rank_actions(
        offers,
        goals=GOALS[domain],
        proposals=proposals,
        project=project,
        max_steps=BUDGET,
    )


def build(corpus):
    native = Native()
    native.close()
    data = json.loads(corpus.read_bytes())
    plans = []
    with Policy(native.bundle, native.exports) as policy:
        cases = (
            case
            for suite in (transfers, machines, bags, shopping, hardware)
            for case in suite()
        )
        for case, recorded in zip(cases, data["cases"], strict=True):
            if (case.domain, case.start, case.refused, case.goal) != tuple(
                recorded[k] for k in ("domain", "start", "refused", "goal")
            ):
                raise ValueError("case mismatch")
            states = {}
            for name, state in case.states.items():
                snapshots = {
                    label: opt.snapshot for label, opt in state.options.items()
                }
                result = plan(policy, case.domain, snapshots)
                # Check parity only after planning. The reference is never passed to plan.
                choices = recorded["states"][name]["choices"]
                if list(snapshots) != list(choices) or {
                    r["action"] for r in result["ranked"]
                } != {
                    label for label, choice in choices.items() if choice["destination"]
                }:
                    raise ValueError((case.domain, name, "guard mismatch"))
                states[name] = result
            plans.append(states)
    return dict(
        cases_sha256=hashlib.sha256(corpus.read_bytes()).hexdigest(), plans=plans
    )


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(json.dumps(build(Path(sys.argv[1])), indent=2) + "\n")
