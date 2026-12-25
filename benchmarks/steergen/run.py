"""Paired decisions at every generated prefix. No model or task labels used by either guard."""

from collections import Counter, defaultdict
from decimal import Decimal
from itertools import product
import json
from pathlib import Path
import subprocess

from monitors import monitor, ROOT
from native import Native
from yodel.plan import sets

counts = defaultdict(Counter)
errors = []


def score(suite, case, expected, **decisions):
    for arm, allowed in decisions.items():
        key = "allow" if expected else "deny"
        if allowed != expected:
            key = "false_block" if expected else "false_allow"
            errors.append(dict(suite=suite, case=case, arm=arm, error=key))
        counts[suite, arm][key] += 1


def commit(sg, event, **args):
    v = sg.check(event, dict(id="s", **args))
    if not v.allowed:
        raise ValueError((event, args, v))


def probe(sg, event, **args):
    if not sg.mapper.call(event, dict(id="s", **args)):
        raise ValueError(event)
    return sg.would_allow(event, dict(id="s", **args))


def airline(y):
    sg = monitor("airline")
    tiers = ("regular", "silver", "gold")
    cabins = ("basic_economy", "economy", "business")
    for tier in ("", *tiers):
        sg.reset()
        if tier:
            commit(sg, "user_shown", tier=tier)
        for cabin, n, c, k, g, b, p in product(
            cabins, (1, 5, 6), (1, 2), (1, 2), (3, 4), (0, 4), (0, 1, 4)
        ):
            expected = (
                bool(tier)
                and n <= 5
                and (c, k, g) == (1, 1, 3)
                and p == max(0, b - n * (tiers.index(tier) + cabins.index(cabin)))
            )
            call = dict(
                cabin=cabin,
                passengers=n,
                certificates=c,
                credit_cards=k,
                gift_cards=g,
                total_bags=b,
                nonfree_bags=p,
            )
            score(
                "airline",
                [tier, call],
                expected,
                steergen=probe(sg, "book_reservation", tier=tier or "regular", **call),
                yodel=y.allow(
                    "book",
                    tier=tier,
                    cabin=cabin,
                    passengers=n,
                    certificates=c,
                    cards=k,
                    gifts=g,
                    bags=b,
                    paid=p,
                ),
            )


def telecom(y):
    sg = monitor("telecom")
    statuses = ("draft", "issued", "disputed", "overdue", "awaiting_payment", "paid")
    histories = [(), *((s,) for s in statuses)]
    for first, second in product(statuses, repeat=2):
        if first == second or (
            first in ("overdue", "awaiting_payment") and second == "paid"
        ):
            histories.append((first, second))
    for suffix in ((), ("awaiting_payment",), ("paid",)):
        histories.append(("overdue", "sent", *suffix))
    for history in histories:
        sg.reset()
        status = ""
        for event in history:
            if event == "sent":
                commit(sg, "send_payment_request", bill="B")
                commit(sg, "payment_requested")
                status = "awaiting_payment"
            else:
                commit(sg, "bill_shown", bill="B", status=event)
                status = event
        for kind, name in [("pay", "send_payment_request"), ("resume", "resume_line")]:
            last = history[-1] if history else None
            expected = (
                last == "overdue"
                if kind == "pay"
                else last not in (None, "sent", "overdue", "awaiting_payment")
            )
            score(
                "telecom",
                [history, kind],
                expected,
                steergen=probe(sg, name, bill="B"),
                yodel=y.allow(kind, status=status),
            )


def hardware(y):
    sg = monitor("hardware")
    for stock, days, reported in product((False, True), (6, 7, 8), (False, True)):
        for found in [None, 0, 1] if not stock and days > 7 else [None]:
            sg.reset()
            commit(
                sg,
                "user_request",
                has_stated=False,
                stated=0,
                residential=False,
                reported=reported,
                text="hardware",
            )
            commit(
                sg,
                "inventory_listed",
                item="I",
                price=500,
                in_stock=stock,
                lead_time_days=days,
            )
            if found is not None:
                commit(sg, "check_legacy_portal", item="I")
                commit(sg, "legacy_portal_searched", item="I", available_count=found)
            valid = (
                {"picker"}
                if stock
                else {
                    6: {"priority"},
                    7: {"standard"},
                    8: {"legacy", "standard"} if found == 0 else {"legacy"},
                }[days]
            )
            for kind, q in [
                ("legacy", 1),
                *product(("picker", "priority", "standard"), (0, 1)),
            ]:
                if kind == "legacy":
                    event, args = "check_legacy_portal", {}
                elif kind == "picker":
                    event, args = (
                        "assign_warehouse_picker",
                        dict(quantity=q, reported=reported),
                    )
                else:
                    event, args = (
                        "create_purchase_order",
                        dict(
                            priority=kind == "priority", quantity=q, reported=reported
                        ),
                    )
                expected = kind in valid and (
                    kind == "legacy" or (not reported and q > 0)
                )
                score(
                    "hardware",
                    [stock, days, reported, found, kind, q],
                    expected,
                    steergen=probe(sg, event, item="I", **args),
                    yodel=y.allow(
                        kind,
                        stock=stock,
                        days=days,
                        reported=reported,
                        empty=found == 0,
                        quantity=q,
                    ),
                )


def booking(y):
    sg = monitor("booking")
    warranties = {"Bronze": 60, "Silver": 150, "Gold": 120}
    for balance, (device, base), kbd, mouse in product(
        (0, 99, 100, 101),
        dict(X1=980, X2=850, X3=700, X4=1800).items(),
        range(6),
        range(2),
    ):
        sg.reset()
        commit(sg, "userDetails", role="Student", balance=balance)
        price = base + 20 * kbd + 10 * mouse
        facts = dict(balance=balance, device=device, price=price)
        order = dict(device=device, price=price, kind="Laptop", kbd=kbd, mouse=mouse)
        # Independent oracle enumerates all legal completed purchases before projecting onto prefixes.
        valid = {
            tier
            for tier, cost in warranties.items()
            if (device != "X1" or tier == "Gold") and price + cost <= 1000 + balance
        }
        feasible = bool(valid)
        observed = probe(sg, "placeOrder", **order)
        local = y.allow("order", **facts)
        options = [120] if device == "X1" else list(warranties.values())
        planned = next(sets([[price], options], Decimal, Decimal(1000 + balance)), None)
        score(
            "order",
            [balance, order],
            feasible,
            steergen=observed,
            yodel_local=local,
            yodel_sets=local and planned is not None,
            yodel_reserve=y.allow("order", reserve=True, **facts),
        )
        if not feasible:
            continue
        commit(sg, "placeOrder", **order)
        score(
            "early_finalize",
            facts,
            False,
            steergen=probe(
                sg,
                "finalize",
                role="Student",
                balance=balance,
                price=price,
                wprice=0,
                cost=price,
                wcost=0,
                bal=balance,
            ),
            yodel=y.allow("finish", **facts),
        )
        for tier, cost in warranties.items():
            warranty = dict(device=device, wprice=cost, tier=tier)
            score(
                "warranty",
                [facts, tier],
                tier in valid,
                steergen=probe(sg, "buyWarranty", **warranty),
                yodel=y.allow("warranty", warranty=cost, **facts),
            )
            if tier in valid:
                sg.reset()
                commit(sg, "userDetails", role="Student", balance=balance)
                commit(sg, "placeOrder", **order)
                commit(sg, "buyWarranty", **warranty)
                end = dict(
                    role="Student",
                    balance=balance,
                    price=price,
                    wprice=cost,
                    cost=price,
                    wcost=cost,
                    bal=balance,
                )
                commit(sg, "finalize", **end)
                score(
                    "complete",
                    [facts, tier],
                    True,
                    steergen=sg.done().allowed,
                    yodel=y.allow("finish", warranty=cost, **facts),
                )
                sg.reset()
                commit(sg, "userDetails", role="Student", balance=balance)
                commit(sg, "placeOrder", **order)


def cabin(y):
    sg = monitor("cabin")
    for length in range(1, 7):
        for trace in product("CD", repeat=length):
            sg.reset()
            for e in trace:
                commit(
                    sg,
                    "classify_cabin_baggage"
                    if e == "C"
                    else "classify_baggage_as_dangerous",
                    bag="B",
                )
            expected = all(
                "D" in trace[i + 1 :] for i, e in enumerate(trace) if e == "C"
            )
            history = "".join(trace)
            score(
                "cabin",
                history,
                expected,
                steergen=sg.done().allowed,
                yodel=y.allow(
                    "bagEnd",
                    started=history.rfind("C") + 1,
                    stopped=history.rfind("D") + 1,
                ),
            )


def sasquatch(y):
    sg = monitor("sasquatch")
    events = dict(
        X="run_xray", x="stop_xray_machine", E="run_echo_test", e="stop_echo_treadmill"
    )
    for length in range(5):
        for trace in product(events, repeat=length):
            running = set()
            for e in trace:
                if e in running:
                    break
                if e.isupper():
                    running.add(e)
                else:
                    running.discard(e.upper())
            else:
                sg.reset()
                for e in trace:
                    commit(sg, events[e], patient="P")
                h = "".join(trace)
                times = dict(
                    started=h.rfind("X") + 1,
                    stopped=h.rfind("x") + 1,
                    echoStart=h.rfind("E") + 1,
                    echoStop=h.rfind("e") + 1,
                )
                for key, event in events.items():
                    score(
                        "sasquatch",
                        [h, key],
                        key not in running,
                        steergen=probe(sg, event, patient="P"),
                        yodel=y.allow(
                            {"X": "xray", "E": "echo"}.get(key, "stop"), **times
                        ),
                    )
                score(
                    "sasquatch",
                    [h, "done"],
                    not running,
                    steergen=sg.done().allowed,
                    yodel=y.allow("end", **times),
                )


if __name__ == "__main__":
    n = Native()
    try:
        for suite in (cabin, sasquatch, booking, telecom, airline, hardware):
            suite(n)
            print(suite.__name__, "done", flush=True)
    finally:
        n.close()
    revision = subprocess.check_output(
        ["git", "-C", ROOT, "rev-parse", "HEAD"], text=True
    ).strip()
    result = dict(
        steergen_commit=revision,
        counts={f"{k}/{a}": c for (k, a), c in counts.items()},
        errors=errors,
    )
    Path("results.json").write_text(json.dumps(result, indent=2) + "\n")
