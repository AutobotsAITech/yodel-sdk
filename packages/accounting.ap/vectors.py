"""Regenerate offline review decisions only after reviewing the sealed program."""

import json
import yodel as y
from domain import NAME, ROOT, BASE, snapshot


def generate():
    cases = y.decode(y.read(ROOT, "tests/cases.json"))
    bundle = y.compile(NAME)
    # Keep the vectors of other packages.
    catalog = y.decode((y.ROOT / "playground/vectors.json").read_bytes())
    for case, variant in [
        ("AP01", "below"),
        ("AP02", "at"),
        ("AP03", "restart"),
        ("AP05", "localAmount"),
        ("AP06", "quantity"),
        ("AP12", "lost"),
    ]:
        snap = snapshot(
            dict(BASE, **cases[case][variant][0]), "T1", y.digest([case, variant])
        )
        if case == "AP05":
            snap["history"]["frozen"] = dict(snap["history"]["frozen"], amount="1")
        decision = y.evaluate(NAME, snap)["decision"]
        path = f"vectors/{case}.json"
        data = dict(
            program=bundle["semanticDigest"],
            snapshot=snap,
            decision=decision,
            message="Offline review only. " + decision["verdict"],
        )
        (ROOT / path).parent.mkdir(exist_ok=True)
        (ROOT / path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        catalog[case] = dict(
            package=NAME, variants={variant: dict(path=path, digest=y.digest(data))}
        )
    (y.ROOT / "playground/vectors.json").write_text(
        json.dumps(catalog, indent=2) + "\n"
    )


if __name__ == "__main__":
    generate()
