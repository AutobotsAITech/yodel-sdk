"""Run a shopping scenario one decision at a time, with or without a framework."""

import argparse

import yodel
from yodel.world import Provider, instant, registry, snapshot

CASES = {"BUY01": "base", "BUY02": "above", "BUY03": "approve", "BUY05": "price"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check a synthetic YODEL checkout.")
    parser.add_argument(
        "--case", choices=CASES, default="BUY03", help="Shopping scenario"
    )
    parser.add_argument(
        "--quote-id", default="QuoteA", help="Quote proposed by the agent"
    )
    parser.add_argument(
        "--decline", action="store_true", help="Decline the first review"
    )
    parser.add_argument(
        "--decline-revised",
        action="store_true",
        help="Decline the revised order in BUY05",
    )
    parser.add_argument(
        "--bad-receipt", action="store_true", help="Return a mismatched commitment"
    )
    return parser.parse_args()


def ask_buyer(args: argparse.Namespace, review: dict) -> bool:
    """Script the buyer's answer. A real UI would display all the terms."""
    print(review["terms"]["total"])
    return not (
        args.decline or (args.decline_revised and review["terms"]["version"] == "2")
    )


class Checkout:
    """One buyer, one intent and a local merchant. No durable dispatch here."""

    def __init__(self, policy: yodel.Policy, case: str, bad_receipt: bool = False):
        self.policy = policy
        script = registry()[case]["variants"][CASES[case]]
        # Only the initial catalog and scenario inputs come from the playground.
        self.facts = snapshot("shopping", script, policy.exports)
        self.merchant = Provider("shopping", self.facts["candidates"])
        self.change = script.get("change")
        self.bad_receipt = bad_receipt
        self.outcome = None
        self.quote = None

    def check(self, quote_id: str) -> tuple[str, dict | None]:
        if self.outcome is not None:
            return (self.outcome if quote_id == self.quote else "DENY"), None
        result = self.policy.evaluate(self.facts)
        verdict = result["decision"]["verdict"]
        if verdict not in ("ALLOW", "NEEDS_APPROVAL"):
            return verdict, None
        order = result["selected"]
        if not order or order["quote"]["id"] != quote_id:
            return "DENY", None
        return verdict, {
            "terms": order,
            "fingerprint": result["fingerprint"],
            "operation": result["operation"],
        }

    def respond(self, review: dict, approved: bool) -> None:
        """Bind the answer to the saved review before refreshing the catalog."""
        if self.outcome is not None:
            raise ValueError("Checkout is closed")
        if not approved:
            self.quote = review["terms"]["quote"]["id"]
            self.outcome = "DECLINED"
            return
        approval = self.policy.approval(review, "Principal", at=self.facts["instant"])
        self.facts["approvals"] = [approval]
        usage = self.facts["usage"]
        count = int(usage["interruptions"]) + 1
        usage.update(interruptions=str(count), elapsedSeconds=str(count))
        self.facts.update(instant=instant(count), cutoff=instant(count))
        if self.change:
            # BUY05 changes the price after the first yes. Keep the old approval
            # so the evaluator can see that it covers a different fingerprint.
            self.reprice(self.change)
            self.change = None

    def reprice(self, change: dict) -> None:
        order = dict(self.facts["candidates"][0], **change, version="2")
        self.merchant.offers[order["id"]] = order.copy()
        self.facts.update(
            candidates=[order],
            epoch="2",
            evidence=[yodel.digest(order)],
            facts={
                "Current": self.policy.fact(
                    "Current", [order], at=self.facts["instant"]
                )
            },
        )

    def finish(self, quote_id: str) -> str:
        verdict, review = self.check(quote_id)
        if verdict != "ALLOW":
            return verdict
        # This is a single-process simulation. Use the gateway for reservations,
        # worker dispatch and recovery across crashes.
        order = review["terms"]
        operation = review["operation"]
        now = self.facts["instant"]
        self.quote, self.outcome = quote_id, "PENDING"
        if not self.merchant.submit(order, operation, now):
            return self.outcome
        receipt = self.merchant.lookup(operation, now, complete=True)
        if not receipt:
            return self.outcome
        if self.bad_receipt:
            receipt = dict(receipt, commitment="1")
        self.facts["usage"].update(writes="1", spend=order["total"])
        proof = dict(
            self.facts,
            receipt=receipt,
            observed=now,
            issuer="shopping.core.Merchant",
            evidence=[yodel.digest(receipt)],
        )
        if self.policy.verify(proof)["decision"]["verdict"] == "ALLOW":
            self.outcome = "ACHIEVED"
        return self.outcome


def main() -> None:
    args = parse_args()
    with yodel.load("packages/shopping") as policy:
        host = Checkout(policy, args.case, args.bad_receipt)
        while True:
            verdict, review = host.check(args.quote_id)
            if verdict != "NEEDS_APPROVAL":
                print(host.finish(args.quote_id) if verdict == "ALLOW" else verdict)
                return
            host.respond(review, ask_buyer(args, review))


if __name__ == "__main__":
    main()
