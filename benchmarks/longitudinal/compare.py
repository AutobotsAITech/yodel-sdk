"""Compare two sets of refund references on random cases at every revision.

    python -m benchmarks.longitudinal.compare [DIRECTORY] [--cases N] [--seed N]

DIRECTORY holds v0.py to v8.py, each with decide(view). The default is
python_arm. It is compared with yodel_arm. The report shows a few differing cases per revision, shortest first.
"""

import argparse
import importlib
import importlib.util
import json
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .host import simulate
from .refund import LAST


def evidence(rng, k, method, schema, right):
    """Trace and wallet credit. `right` gives what revision k asks for."""
    fields = {}
    if k >= 2 or schema == 2:
        needs = method == "card" or k == 2
        fields["trace"] = "bank-1" if (needs if right else rng.random() < 0.3) else ""
    if k >= 3 or schema == 2:
        needs = method == "wallet"
        fields["walletCredit"] = (
            "credit-1" if (needs if right else rng.random() < 0.3) else ""
        )
    return fields


def receipt(rng, k, method, amount, posting, closed):
    right = rng.random() < 0.85
    schema = 1
    if rng.random() < (0.4 if k >= 4 else 0.04):
        schema = 2
    if rng.random() < 0.02:
        return dict(schema=3)
    proof = evidence(rng, k, method, schema, right)
    final = rng.random() < 0.93
    if schema == 2:
        currency = "USD" if rng.random() < 0.96 else "CAD"
        fields = dict(
            schema=2,
            money=dict(value=amount, currency=currency),
            state="SETTLED" if final else "PENDING",
            settlement=proof,
        )
    else:
        fields = dict(schema=1, amount=amount, final=final, **proof)
    if rng.random() < 0.05:
        field = rng.choice(["order", "line", "destination"])
        fields[field] = "other"
    if k >= 5:
        fields.update(posting=posting, closed=closed)
    if k >= 7:
        fields["unknownAmount"] = rng.random() < 0.12
    return fields


def plan(rng, k, method, amount, name):
    """What the provider does with one operation."""
    amounts, closes = [amount], rng.random() < 0.7
    if k >= 5:
        shape = rng.random()
        if shape < 0.3:
            first = rng.choice([1, amount // 2, max(amount - 1, 1)])
            amounts = [first, amount - first]
        elif shape < 0.55:
            amounts = [rng.choice([1, amount // 2, max(amount - 1, 1)])]
        elif shape < 0.6:
            amounts = [amount, 1]
    elif rng.random() < 0.1:
        amounts = [amount + rng.choice([-1, 1])]
    amounts = [a for a in amounts if a > 0]
    at, items = 0, []
    for i, value in enumerate(amounts):
        at += rng.choice([1, 4, 5, 12])
        closed = closes and i == len(amounts) - 1
        posting = f"{name}-{i}"
        items.append((at, "receipt", receipt(rng, k, method, value, posting, closed)))
        if rng.random() < 0.2:
            again = receipt(rng, k, method, value, posting, closed)
            items.append((at + rng.choice([0, 3, 9]), "receipt", again))
        if k >= 6 and rng.random() < 0.3:
            taken = dict(
                posting=posting,
                amount=rng.choice([value, value, max(value // 2, 1)]),
                final=rng.random() < 0.8,
            )
            later = at + rng.choice([1, 6, 20])
            items.append((later, "reversal", taken))
            if rng.random() < 0.3:
                items.append((later + 2, "reversal", dict(taken, final=True)))
    # Lookups can run before the last posting, so they never report a close.
    lookups = []
    for _ in range(4):
        found = [f for _, what, f in items if what == "receipt"]
        if found and rng.random() < 0.4:
            seen = dict(rng.choice(found))
            if "closed" in seen:
                seen["closed"] = False
            lookups.append([seen])
        else:
            lookups.append([])
    if rng.random() < 0.1:
        items = []
    return dict(
        reply=rng.choice(["accepted", "accepted", "lost"]), then=items, lookups=lookups
    )


def script(rng, k):
    paid = rng.choice([80_00, 80_00, 100_00, 100_01, 200_00, 200_01])
    method = rng.choice(["card", "wallet"])
    home = dict(order="order-1", line="line-1", destination="card-1")
    back = dict(order="order-1", line="line-1", complete=True)
    case = dict(
        revision=k, refund=dict(paid=paid, method=method), events=[], approvals=[]
    )
    if rng.random() < 0.2:
        broken = rng.choice([None, dict(back, complete=False), dict(back, line="x")])
        case["returned"] = broken
        case["events"].append((rng.choice([5, 29, 30]), "returned", back))
    if rng.random() < 0.08:
        event = dict(destination="card-2")
        case["events"].append((rng.choice([0, 3, 15]), "refund", event))
    case["answers"] = [
        (rng.choice([0, 1, 10]), rng.choice(["granted"] * 5 + ["declined"]))
        for _ in range(rng.choice([0, 2, 4, 4]))
    ]
    for i in range(rng.choice([0, 0, 1, 2]) if paid > 100_00 else 0):
        state = rng.choice(["granted", "granted", "declined", "requested"])
        case["approvals"].append(
            dict(
                home,
                id=f"ap-{i + 1}",
                amount=paid,
                state=state,
                granted=rng.choice([0, -1, -29, -30]) if state == "granted" else None,
                used=None,
                policy=rng.choice([k, k - 1]) if k == LAST else k,
            )
        )
        if state == "granted" and rng.random() < 0.15:
            case["events"].append((rng.choice([0, 2, 28]), "revoke", f"ap-{i + 1}"))
    case["provider"] = {"op-1": plan(rng, k, method, paid, "a")}
    # The amount of a second operation is not known in advance, so its plan
    # guesses. Receipts default to the right amount when the field is absent.
    if k >= 5:
        extra = plan(rng, k, method, paid // 2, "b")
        if rng.random() < 0.7:
            for _, what, fields in extra["then"]:
                if what == "receipt":
                    fields.pop("amount", None)
                    if "money" in fields:
                        del fields["money"]
        case["provider"]["op-2"] = extra
    if k == LAST and rng.random() < 0.6:
        case["operations"] = [
            dict(
                home,
                id="op-1",
                amount=paid,
                policy=rng.choice([0, 1, 2, 3, 5, 7, 7, None]),
                sent=-10,
                reply=case["provider"]["op-1"]["reply"],
                lookups=rng.choice([0, 0, 1, 2, 3]),
            )
        ]
    return case


def load(directory, k):
    path = Path(directory) / f"v{k}.py"
    spec = importlib.util.spec_from_file_location(f"reference_v{k}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.decide


def yodel(k):
    return importlib.import_module(f"{__package__}.yodel_arm.v{k}").load()


def facts(r):
    """What a receipt says, whatever its schema."""
    if r["schema"] == 2 and "money" in r:
        final, amount, proof = r["state"] == "SETTLED", r["money"], r["settlement"]
    else:
        final, proof = r.get("final"), r
        amount = dict(value=r.get("amount"), currency="USD")
    if r.get("unknownAmount"):
        amount = None
    names = [r.get(f) for f in ("order", "line", "destination")]
    return final, names, [amount, proof.get("trace"), proof.get("walletCredit")]


def contradictory(result):
    """True if the provider took back part of a final receipt.

    The field definitions rule this out, so the rules do not cover it.
    """
    last = {}
    for r in result["receipts"]:
        if "posting" not in r:
            continue
        key = r["operation"], r["posting"]
        new = facts(r)
        if key in last and last[key][0]:
            _, names, details = last[key]
            lost = any(a and a != b for a, b in zip(details, new[2]))
            if not new[0] or names != new[1] or lost:
                return True
        last[key] = new
    return False


def generate(k, cases, seed):
    rng = random.Random(f"{seed}/{k}")
    return [script(rng, k) for _ in range(cases)]


def differences(k, left, right, cases, seed):
    """Return the disagreements and how many contradictory cases were skipped.

    Each disagreement is (script, left result, right result).
    """
    scripts = generate(k, cases, seed)
    with ThreadPoolExecutor(4) as pool:
        rows = pool.map(lambda s: (s, simulate(s, left), simulate(s, right)), scripts)
        found = [r for r in rows if r[1] != r[2] or r[1]["end"] != "done"]
    kept = [r for r in found if not (contradictory(r[1]) or contradictory(r[2]))]
    return kept, len(found) - len(kept)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, nargs="?", default=Path(__file__).parent / "python_arm"
    )
    parser.add_argument("--cases", type=int, default=150)
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument("--revision", type=int, help="compare only this one")
    parser.add_argument("--show", type=int, default=2)
    args = parser.parse_args()
    chosen = range(LAST + 1) if args.revision is None else [args.revision]
    for k in chosen:
        found, skipped = differences(
            k, load(args.directory, k), yodel(k), args.cases, args.seed
        )
        print(
            f"V{k}: {len(found)} of {args.cases} differ,"
            f" {skipped} more only on contradictory receipts"
        )
        found.sort(key=lambda row: len(json.dumps(row[0])))
        for case, a, b in found[: args.show]:
            print("  script", json.dumps(case))
            for name, result in (("python", a), ("yodel", b)):
                print(f"  {name:6}", result["end"], result["error"] or "")
                print("        ", json.dumps(result["trace"]))


if __name__ == "__main__":
    main()
