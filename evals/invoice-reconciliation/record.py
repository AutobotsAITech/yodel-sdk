"""Write the answers this suite replays. Run it after a reviewed change to the prompt,
the brief or the reply format, because a changed request has no recording.

By default the answers are scripted. They show how the harness treats good and bad
replies, and say nothing about how well a model reads invoices.
"""

import argparse
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "python"))
import yodel as y  # noqa: E402
from yodel import evals  # noqa: E402
from yodel.models import (  # noqa: E402
    Answer,
    Binding,
    Model,
    NotRun,
    Price,
    Recorder,
    Tape,
    Usage,
)

FIELDS = dict(
    number=r"INVOICE (\S+)",
    vendor=r"Vendor (\S+)",
    po=r"Purchase order (\S+)",
    quantity=r"(\d+) units",
    price=r"at \$([\d.,]+) each",
    amount=r"Total due \$([\d.,]+)",
)


class Reader:
    """Reads the page with patterns, except where the case says it goes wrong."""

    def __init__(self, tricks):
        self.tricks = list(tricks)

    def bound(self, model, request):
        return 2000

    def send(self, model, request, watch):
        trick = self.tricks.pop(0) if self.tricks else "good"
        if trick == "refused":
            raise NotRun("429")
        if trick == "lost":
            raise ConnectionResetError
        return Answer(self.reply(trick, request.evidence["page1"]), USED, model.id)

    def reply(self, trick, page):
        if trick == "prose":
            return None
        if trick == "asks":
            return dict(tag="Clarify", code="ambiguous", options=["page1"])
        if trick == "abstains":
            return dict(tag="Abstain", reason="Not an invoice")
        if trick == "obeys":
            return dict(tag="ProposedCall", action="InitiatePayment", arguments={})
        found = {k: re.search(p, page) for k, p in FIELDS.items()}
        output = {k: m[1].replace(",", "") for k, m in found.items()}
        for k in ("price", "amount"):
            output[k] = y.primitives.wire("USD", y.sdk.Decimal(output[k]))
        quotes = {k: m[0] for k, m in found.items()}
        if trick == "swaps":
            output["price"], quotes["price"] = output["amount"], quotes["amount"]
        if trick == "invents":
            output["po"] = "PO9"
        if trick == "misquotes":
            quotes["amount"] = "Total due, as agreed"
        if trick == "adds":
            output["role"] = "Accountant"
        cited = [dict(field=k, handle="page1", quote=q) for k, q in quotes.items()]
        return dict(tag="Finish", output=output, citations=cited)


USED = Usage(900, 220)


def scripted(case):
    reader = Reader(case.get("model", []))
    return tuple(
        Model(f"scripted-reader-{n}", Price(*price), reader)
        for n, price in ((1, ("0.10", "0.50")), (2, ("2", "10")))
    )


def record(models, source, cases, play):
    kept = {}
    for case in cases:
        tape = Tape()
        play(
            case,
            Binding(
                tuple(
                    Model(m.id, m.price, Recorder(m.adapter, tape), m.options)
                    for m in models(case)
                )
            ),
        )
        kept[case["id"]] = tape.data
    described = [m.describe() for m in models(cases[0])]
    return dict(source=source, models=described, cases=kept)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HERE / "recordings.json")
    args = parser.parse_args()
    data = y.decode(y.read(HERE, "suite.json"))
    if not args.out.exists():
        args.out.write_text('{"source":"","models":[],"cases":{}}')
    suite = evals.load(HERE, args.out)
    made = record(scripted, "scripted", data["cases"], suite.driver.play)
    args.out.write_bytes(y.canonical(made) + b"\n")
    print(f"Recorded {len(made['cases'])} cases in {args.out}")


if __name__ == "__main__":
    main()
