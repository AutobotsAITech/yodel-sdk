"""Do both guards decide alike? Random calls in tau2's own environment, no model.

    $PY parity.py [walks]            random walks on tasks outside the base split
    $PY parity.py --references       every base task's completed reference solution
"""

import json
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from guard import YodelGuard, load

STEPS = 40


def world():
    from benchmark.tau2 import env

    env.quiet()
    base = set(env.task_ids("telecom", "base"))
    return [t for t in env.tasks("telecom", "full") if t.id not in base]


def walk(seeds):
    from benchmark.tau2.validate import Replay, _phone
    from src.guard import ToolCall, Verdict
    from tau2.data_model.message import ToolCall as Sent

    policy, tasks = load(), world()
    billing = [t for t in tasks if "overdue" in t.id or "contract_end" in t.id]
    counts, differ = Counter(), []
    for seed in seeds:
        rng = random.Random(seed)
        # Billing tasks are 11 of the 2,171 here, so give them half of the walks.
        task = rng.choice(billing if seed % 2 else tasks)
        r = Replay("telecom", task)
        mine = YodelGuard(policy, Verdict)
        db, phone = r.env.tools.db, _phone(task)
        me = next(c for c in db.customers if any(x.phone_number == phone for x in db.lines if x.line_id in c.line_ids))
        others = [c for c in db.customers if c is not me and c.line_ids]
        trace = []
        for _ in range(STEPS):
            c = me if rng.random() < 0.9 else rng.choice(others)
            line = rng.choice(c.line_ids if rng.random() < 0.97 else others[0].line_ids)
            bill = rng.choice((c.bill_ids or ["B9999"]) if rng.random() < 0.97 else ["B9999"])
            phones = [x.phone_number for x in db.lines if x.line_id in c.line_ids]
            both = dict(customer_id=c.customer_id, line_id=line)
            name, args = rng.choice([
                ("get_customer_by_phone", dict(phone_number=phone if c is me and rng.random() < 0.8 else rng.choice(phones))),
                ("get_customer_by_id", dict(customer_id=c.customer_id)),
                ("get_customer_by_name", dict(full_name=c.full_name, dob=str(c.date_of_birth))),
                ("get_details_by_id", dict(id=rng.choice([line, bill, c.customer_id, "P1002", "D1001", "L9999"]))),
                ("get_details_by_id", dict(id=line)),
                ("get_bills_for_customer", dict(customer_id=c.customer_id)),
                ("get_data_usage", both), ("enable_roaming", both), ("disable_roaming", both),
                ("suspend_line", dict(both, reason="x")), ("resume_line", both), ("resume_line", both),
                ("send_payment_request", dict(customer_id=c.customer_id, bill_id=bill)),
                ("refuel_data", dict(both, gb_amount=rng.choice([0, -1, 0.5, 1, 2, 2.0, 2.01, 5, "2", None]))),
                ("transfer_to_human_agents", dict(summary="x")),
                ("get_data_usage", dict(customer_id=c.customer_id)),
                ("@pay", {}),
            ])
            if name == "@pay":
                r.user("make_payment", {})
                continue
            call = ToolCall(name, args, "c")
            theirs, ours = r.guard.check(call), mine.check(call)
            counts[name, theirs.allowed, ours.allowed] += 1
            trace.append((name, args, theirs.allowed, ours.allowed))
            if theirs.allowed != ours.allowed:
                differ.append(dict(seed=seed, trace=trace[:], yodel=ours.feedback, steergen=theirs.feedback[:300]))
                break  # after this the two are in different states
            if theirs.allowed:
                out = r.env.get_response(Sent(id="c", name=name, arguments=args, requestor="assistant"))
                for g in (r.guard, mine):
                    g.observe(call, out.content or "", bool(out.error))
    return counts, differ


def reference(ids):
    """References replayed with YODEL in SteerGen's place, by its own admissibility check."""
    from benchmark.tau2 import env, validate
    from src.guard import Verdict

    env.quiet()
    policy = load()
    validate.guard = lambda domain, enforce=True: YodelGuard(policy, Verdict, enforce=enforce)
    return {t.id: validate._telecom(t).refusals for t in env.tasks("telecom", "base") if t.id in ids}


def early_line(found):
    """The one known difference: a line was shown before the phone lookup of its customer.

    SteerGen decides whose line it is as it is shown and never again. YODEL asks when it decides.
    """
    shown = False
    for name, args, *_ in found["trace"]:
        if name == "get_details_by_id" and args["id"].startswith("L"):
            shown = True
        if name == "get_customer_by_phone" and shown:
            return True
    return False


def split(items, n=8):
    return [items[i::n] for i in range(n)]


if __name__ == "__main__":
    with ProcessPoolExecutor(8) as pool:
        if "--references" in sys.argv:
            from benchmark.tau2 import env

            env.quiet()
            refused = {}
            for part in pool.map(reference, split(env.task_ids("telecom", "base"))):
                refused |= part
            bad = {k: v for k, v in refused.items() if v}
            print(json.dumps(dict(tasks=len(refused), refused=bad), indent=1, default=str))
            sys.exit(bool(bad))
        total, differ = Counter(), []
        walks = int(sys.argv[1]) if len(sys.argv) > 1 else 400
        for counts, found in pool.map(walk, split(range(walks))):
            total += counts
            differ += found
    for (name, a, b), n in sorted(total.items()):
        print(f"{name:26} steergen={'allow' if a else 'deny':5} yodel={'allow' if b else 'deny':5} {n}")
    print(sum(total.values()), "decisions,", len(differ), "differences")
    unknown = [d for d in differ if not early_line(d)]
    print(len(unknown), "of them not explained by a line shown before the phone lookup")
    json.dump(differ, open(sys.argv[2] if len(sys.argv) > 2 else "/dev/null", "w"), indent=1, default=str)
    sys.exit(bool(unknown))
