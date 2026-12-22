"""Shared offline shopping scenarios for the two framework examples."""

import argparse

import yodel


CASES = {"BUY01": None, "BUY02": "above", "BUY03": "approve", "BUY05": "price"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Replay a synthetic YODEL checkout.")
    parser.add_argument(
        "--case", choices=CASES, default="BUY03", help="Shopping fixture"
    )
    parser.add_argument(
        "--quote-id", default="QuoteA", help="Quote proposed by the agent"
    )
    parser.add_argument(
        "--decline", action="store_true", help="Decline if asked for consent"
    )
    return parser.parse_args()


class Checkout:
    """Expose one snapshot at a time from a recorded synthetic checkout."""

    def __init__(self, case: str):
        self.run = yodel.Fixture(case, variant=CASES[case]).run()
        self.index = 0

    def replay_review(self) -> None:
        # BUY05's next snapshot includes a price change after consent.
        self.index += 1

    def check(self, quote_id: str) -> tuple[str, dict | None]:
        # Keep the recorded receipt and its evidence out of authorization, along
        # with the usage that this same checkout added afterwards.
        proposal = self.run["snapshots"][self.index].copy()
        if "receipt" in proposal:
            proposal.pop("receipt")
            proposal.pop("issuer", None)
            proposal["evidence"] = []
            proposal["usage"] = dict(proposal["usage"], writes="0", spend="0")

        result = yodel.evaluate("shopping", proposal)
        verdict = result["decision"]["verdict"]
        if verdict not in ("ALLOW", "NEEDS_APPROVAL"):
            return verdict, None
        order = result["selected"]
        if not order or order["quote"]["id"] != quote_id:
            return "DENY", None
        return verdict, order

    def finish(self, quote_id: str) -> str:
        # A framework approval alone cannot authorize checkout.
        verdict, _ = self.check(quote_id)
        if verdict != "ALLOW":
            return verdict

        # Replay the merchant's response. No external tool is dispatched.
        snapshot = self.run["snapshots"][self.index]
        proof = yodel.verify("shopping", snapshot)["decision"]["verdict"]
        if proof != "ALLOW":
            return proof
        return self.run["events"][self.index]["objective"]
