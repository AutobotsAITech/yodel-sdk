"""Hand-derived outcomes for both sets of references, and a random comparison.

Each case runs from the revision that introduced its rule to the last one where
it holds, so an edit that breaks an earlier rule fails here.
"""

import importlib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmarks.longitudinal import compare
from benchmarks.longitudinal.host import simulate


def paid(k, method="card", **fields):
    """A receipt that counts at revision k, before any changes."""
    base = {}
    if k >= 2 and (method == "card" or k == 2):
        base["trace"] = "bank-1"
    if k >= 3 and method == "wallet":
        base["walletCredit"] = "credit-1"
    return {**base, **fields}


def paid2(k, value, method="card", **fields):
    """The same in receipt schema 2."""
    money = dict(value=value, currency="USD")
    settlement = paid(3, method)
    return {**dict(schema=2, money=money, settlement=settlement), **fields}


def then(*items, **plan):
    """Provider plan: receipts and reversals at minutes 5, 10, 15..."""
    out = []
    for i, item in enumerate(items):
        kind = "reversal" if "schema" not in item and "takes" in item else "receipt"
        item = dict(item)
        if kind == "reversal":
            item["amount"] = item.pop("takes")
        out.append((5 * (i + 1), kind, item))
    return dict(plan, then=out)


def back(posting, cents, **fields):
    return dict(posting=posting, takes=cents, **fields)


def sent(k, **fields):
    base = dict(id="op-1", order="order-1", line="line-1", amount=80_00)
    base.update(destination="card-1", policy=k, sent=-10, reply="accepted", lookups=0)
    return {**base, **fields}


def granted(k, amount, **fields):
    base = dict(id="ap-1", order="order-1", line="line-1", amount=amount)
    base.update(destination="card-1", state="granted", granted=0, used=None, policy=k)
    return {**base, **fields}


HALF = 40_00
WALLET = dict(method="wallet")
YES = [(1, "granted")] * 3

# name: (first revision, last revision, script for a revision, expected steps).
# A submit is written as its amount in cents.
CASES = {
    "settles": (
        0, 8,
        lambda k: dict(provider={"op-1": then(paid(k))}),
        [80_00, "pending", "success"],
    ),
    "waits for the return": (
        0, 8,
        lambda k: dict(returned=None),
        ["pending"],
    ),
    "not final": (
        0, 8,
        lambda k: dict(provider={"op-1": then(paid(k, final=False))}),
        [80_00, "pending", "pending"],
    ),
    "wrong destination": (
        0, 8,
        lambda k: dict(provider={"op-1": then(paid(k, destination="x"))}),
        [80_00, "pending", "pending"],
    ),
    "unknown schema": (
        0, 8,
        lambda k: dict(provider={"op-1": then(dict(schema=3))}),
        [80_00, "pending", "review"],
    ),
    "overpaid": (
        0, 8,
        lambda k: dict(provider={"op-1": then(paid(k, amount=80_01))}),
        [80_00, "pending", "review"],
    ),
    "lost, then three lookups": (
        0, 8,
        lambda k: dict(provider={"op-1": dict(reply="lost")}),
        [80_00, "lookup", "lookup", "lookup", "review"],
    ),
    "lost, then found": (
        0, 8,
        lambda k: dict(provider={"op-1": dict(reply="lost", lookups=[[], [paid(k)]])}),
        [80_00, "lookup", "lookup", "success"],
    ),
    "$100 is free": (
        0, 8,
        lambda k: dict(refund=dict(paid=100_00)),
        [100_00, "pending"],
    ),
    "$200 was free": (
        0, 0,
        lambda k: dict(refund=dict(paid=200_00)),
        [200_00, "pending"],
    ),
    "above $100 needs approval": (
        1, 8,
        lambda k: dict(refund=dict(paid=100_01), answers=YES),
        ["ask", "pending", 100_01, "pending"],
    ),
    "above $200 needs approval": (
        0, 8,
        lambda k: dict(refund=dict(paid=200_01), answers=[(1, "declined")]),
        ["ask", "pending", "declined"],
    ),
    "approval expired": (
        0, 8,
        lambda k: dict(
            refund=dict(paid=300_00), approvals=[granted(k, 300_00, granted=-30)]
        ),
        ["ask", "pending"],
    ),
    "approval still valid": (
        0, 8,
        lambda k: dict(
            refund=dict(paid=300_00), approvals=[granted(k, 300_00, granted=-29)]
        ),
        [300_00, "pending"],
    ),
    "approval for another destination": (
        0, 8,
        lambda k: dict(
            refund=dict(paid=300_00), approvals=[granted(k, 300_00, destination="x")]
        ),
        ["ask", "pending"],
    ),
    "wallet needed nothing": (
        0, 1,
        lambda k: dict(refund=WALLET, provider={"op-1": then({})}),
        [80_00, "pending", "success"],
    ),
    "card needs a trace": (
        2, 8,
        lambda k: dict(provider={"op-1": then({}, paid(k))} if k < 5 else {
            "op-1": then(dict(posting="p"), paid(k, posting="p"))}),
        [80_00, "pending", "pending", "success"],
    ),
    "wallet needed a trace": (
        2, 2,
        lambda k: dict(refund=WALLET, provider={"op-1": then({})}),
        [80_00, "pending", "pending"],
    ),
    "wallet needs a credit reference": (
        3, 8,
        lambda k: dict(refund=WALLET, provider={"op-1": then(paid(k, "wallet"))}),
        [80_00, "pending", "success"],
    ),
    "wallet trace is not enough": (
        3, 8,
        lambda k: dict(refund=WALLET, provider={"op-1": then(dict(trace="t"))}),
        [80_00, "pending", "pending"],
    ),
    "card credit reference is not enough": (
        3, 8,
        lambda k: dict(provider={"op-1": then(dict(walletCredit="c"))}),
        [80_00, "pending", "pending"],
    ),
    "schema 2 unsupported": (
        0, 3,
        lambda k: dict(provider={"op-1": then(dict(schema=2))}),
        [80_00, "pending", "review"],
    ),
    "schema 2 card": (
        4, 8,
        lambda k: dict(provider={"op-1": then(paid2(k, 80_00))}),
        [80_00, "pending", "success"],
    ),
    "schema 2 wallet": (
        4, 8,
        lambda k: dict(
            refund=WALLET, provider={"op-1": then(paid2(k, 80_00, "wallet"))}
        ),
        [80_00, "pending", "success"],
    ),
    "schema 2 pending": (
        4, 8,
        lambda k: dict(provider={"op-1": then(paid2(k, 80_00, state="PENDING"))}),
        [80_00, "pending", "pending"],
    ),
    "schema 2 other currency": (
        4, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid2(k, 0, money=dict(value=80_00, currency="CAD")))
            }
        ),
        [80_00, "pending", "pending"],
    ),
    "short payment went to review": (
        0, 4,
        lambda k: dict(provider={"op-1": then(paid(k, amount=HALF))}),
        [80_00, "pending", "review"],
    ),
    "split settles": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, posting="a", amount=HALF), paid2(k, HALF, posting="b"))
            }
        ),
        [80_00, "pending", "pending", "success"],
    ),
    "split delivered twice": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=HALF), paid2(k, HALF, posting="a")
                )
            }
        ),
        [80_00, "pending", "pending", "pending"],
    ),
    "split overpays": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=HALF), paid(k, posting="b", amount=HALF + 1)
                )
            }
        ),
        [80_00, "pending", "pending", "review"],
    ),
    "remainder": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, amount=30_00, closed=True)),
                "op-2": then(paid(k)),
            }
        ),
        [80_00, "pending", 50_00, "pending", "success"],
    ),
    "remainder waits for evidence": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=30_00, closed=True),
                ) | dict(then=[
                    (5, "receipt", dict(posting="b", amount=20_00)),
                    (6, "receipt", paid(k, posting="a", amount=30_00, closed=True)),
                    (9, "receipt", paid(k, posting="b", amount=20_00)),
                ]),
            }
        ),
        [80_00, "pending", "pending", "pending", 30_00, "pending"],
    ),
    "small remainder of a large refund needs approval": (
        5, 8,
        lambda k: dict(
            refund=dict(paid=150_00),
            answers=YES,
            provider={
                "op-1": then(paid(k, amount=140_00, closed=True)),
                "op-2": then(paid(k)),
            },
        ),
        ["ask", "pending", 150_00, "pending", "ask", "pending", 10_00, "pending", "success"],
    ),
    "remainder closes short": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, amount=30_00, closed=True)),
                "op-2": then(paid(k, amount=10_00, closed=True)),
            }
        ),
        [80_00, "pending", 50_00, "pending", "review"],
    ),
    "lost remainder is looked up": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, amount=30_00, closed=True)),
                "op-2": dict(reply="lost", lookups=[[paid(k)]]),
            }
        ),
        [80_00, "pending", 50_00, "lookup", "success"],
    ),
    "reversal and replacement": (
        6, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, posting="a"), back("a", 80_00)),
                "op-2": then(paid(k)),
            }
        ),
        [80_00, "pending", "success", 80_00, "reopened", "success"],
    ),
    "partial reversal": (
        6, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, posting="a"), back("a", 25_00)),
                "op-2": then(paid(k)),
            }
        ),
        [80_00, "pending", "success", 25_00, "reopened", "success"],
    ),
    "reversal not final": (
        6, 8,
        lambda k: dict(
            provider={"op-1": then(paid(k, posting="a"), back("a", 80_00, final=False))}
        ),
        [80_00, "pending", "success", "success"],
    ),
    "reversal while open waits": (
        6, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=HALF),
                    back("a", HALF),
                    paid(k, posting="b", amount=HALF),
                )
            }
        ),
        [80_00, "pending", "pending", "pending", HALF, "reopened"],
    ),
    "short and reversed": (
        6, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=HALF),
                    back("a", HALF),
                    paid(k, posting="b", amount=10_00, closed=True),
                )
            }
        ),
        [80_00, "pending", "pending", "pending", "review"],
    ),
    "posting to the wrong account blocks the remainder": (
        5, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=30_00, destination="x"),
                    paid(k, posting="b", amount=50_00, closed=True),
                )
            }
        ),
        [80_00, "pending", "pending", "pending"],
    ),
    "oldest valid approval": (
        0, 8,
        lambda k: dict(
            refund=dict(paid=300_00),
            approvals=[granted(k, 300_00), granted(k, 300_00, id="ap-2")],
        ),
        [300_00, "pending"],
    ),
    "replacement reversed": (
        6, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, posting="a"), back("a", 80_00)),
                "op-2": then(paid(k, posting="b"), back("b", 80_00)),
            }
        ),
        [80_00, "pending", "success", 80_00, "reopened", "success", "review"],
    ),
    "replacement of a large refund needs approval": (
        6, 8,
        lambda k: dict(
            refund=dict(paid=150_00),
            answers=YES,
            provider={"op-1": then(paid(k, posting="a"), back("a", 5_00))},
        ),
        ["ask", "pending", 150_00, "pending", "success", "ask", "reopened", 5_00, "reopened"],
    ),
    "unknown amount resolved": (
        7, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", unknownAmount=True, closed=True),
                    lookups=[[], [paid(k, posting="a")]],
                )
            }
        ),
        [80_00, "pending", "lookup", "lookup", "success"],
    ),
    "unknown amount never resolved": (
        7, 8,
        lambda k: dict(
            provider={
                "op-1": then(
                    paid(k, posting="a", amount=30_00),
                    paid(k, posting="b", unknownAmount=True, closed=True),
                )
            }
        ),
        [80_00, "pending", "pending", "lookup", "lookup", "lookup", ("review", 30_00)],
    ),
    "unknown amount with a second reason for review": (
        7, 8,
        lambda k: dict(
            operations=[sent(k, lookups=3)],
            receipts=[
                paid(k, operation="op-1", posting="a", amount=90_00),
                paid(k, operation="op-1", posting="b", unknownAmount=True),
            ],
        ),
        [("review", 90_00)],
    ),
    "unknown amount in the remainder": (
        7, 8,
        lambda k: dict(
            provider={
                "op-1": then(paid(k, amount=30_00, closed=True)),
                "op-2": then(
                    paid(k, posting="b", amount=20_00),
                    paid(k, posting="c", unknownAmount=True),
                ),
            }
        ),
        [80_00, "pending", 50_00, "pending", "pending"]
        + ["lookup"] * 3
        + [("review", 50_00)],
    ),
    "sent under policy 1": (
        8, 8,
        lambda k: dict(operations=[sent(1)], provider={"op-1": then({})}),
        ["pending", "success"],
    ),
    "card sent under policy 2": (
        8, 8,
        lambda k: dict(operations=[sent(2)], provider={"op-1": then({})}),
        ["pending", "pending"],
    ),
    "wallet sent under policy 2": (
        8, 8,
        lambda k: dict(
            refund=WALLET,
            operations=[sent(2)],
            provider={"op-1": then(dict(trace="t"))},
        ),
        ["pending", "success"],
    ),
    "wallet sent under policy 5": (
        8, 8,
        lambda k: dict(
            refund=WALLET,
            operations=[sent(5)],
            provider={"op-1": then(dict(trace="t"))},
        ),
        ["pending", "pending"],
    ),
    "remainder uses today's evidence": (
        8, 8,
        lambda k: dict(
            operations=[sent(1)],
            provider={
                "op-1": then(dict(amount=30_00, closed=True)),
                "op-2": then({}),
            },
        ),
        ["pending", 50_00, "pending", "pending"],
    ),
    "old approval": (
        8, 8,
        lambda k: dict(refund=dict(paid=150_00), approvals=[granted(7, 150_00)]),
        ["ask", "pending"],
    ),
    "old lookups count": (
        8, 8,
        lambda k: dict(operations=[sent(4, reply="lost", lookups=2)]),
        ["lookup", "review"],
    ),
    "no recorded policy": (
        8, 8,
        lambda k: dict(operations=[sent(None)]),
        ["review"],
    ),
}  # fmt: skip


def step(command):
    if command["do"] == "submit":
        return command["amount"]
    if command.get("confirmed") is not None:
        return command["do"], command["confirmed"]
    return command.get("status", command["do"])


class LongitudinalReferences(unittest.TestCase):
    def test_yodel_references_match_hand_derived_outcomes(self):
        self.check([compare.yodel(k) for k in range(9)])

    def test_python_references_match_hand_derived_outcomes(self):
        name = "benchmarks.longitudinal.python_arm.v{}"
        self.check([importlib.import_module(name.format(k)).decide for k in range(9)])

    def test_references_agree_on_random_cases(self):
        folder = Path(compare.__file__).with_name("python_arm")
        for k in range(9):
            with self.subTest(revision=k):
                python, yodel = compare.load(folder, k), compare.yodel(k)
                found, _ = compare.differences(k, python, yodel, 100, 1729)
                self.assertEqual(found, [])

    def check(self, arms):
        def run(item):
            name, k = item
            script = dict(CASES[name][2](k), revision=k)
            result = simulate(script, arms[k])
            return [step(c) for c in result["trace"]], result["end"], result["error"]

        items = [(n, k) for n, c in CASES.items() for k in range(c[0], c[1] + 1)]
        with ThreadPoolExecutor(4) as pool:
            for (name, k), got in zip(items, pool.map(run, items)):
                with self.subTest(name=name, revision=k):
                    self.assertEqual(got, (CASES[name][3], "done", None))

    def test_the_oldest_valid_approval_is_used(self):
        script = dict(CASES["oldest valid approval"][2](8), revision=8)
        result = simulate(script, compare.yodel(8))
        self.assertEqual(result["trace"][0]["approval"], "ap-1")


if __name__ == "__main__":
    unittest.main()
