"""Evaluate sealed observations in the installed wheel without a gateway."""

from yodel import cli, digest, evaluate, inputs, inquiry, vectors, canonical
from yodel.world import registry, snapshot

# Reviewed decision boundaries. Keep separate from the candidate's answers.
EXPECTED = {
    "DIN01.base": "ALLOW",
    "DIN03.decline": "NEEDS_APPROVAL",
    "BUY03.approve": "NEEDS_APPROVAL",
    "BUY02.above": "DENY",
    "RET01.base": "ALLOW",
    "inquiry": "NEEDS_APPROVAL",
    "AP03": "NEEDS_APPROVAL",
    "X05": "NEEDS_APPROVAL",
}


def shadow():
    rows = {}
    for key, expected in EXPECTED.items():
        if "." in key:
            case, variant = key.split(".")
            entry = registry()[case]
            name = entry["name"]
            snap = snapshot(name, entry["variants"][variant], inputs(name)["exports"])
            decision = evaluate(name, snap)["decision"]
        else:
            record = inquiry.run("resolved") if key == "inquiry" else vectors.run(key)
            if record["adapter"]:
                raise ValueError("SHADOW_EFFECT")
            decision = record["decision"]
        if decision["verdict"] != expected:
            raise ValueError("SHADOW_DRIFT " + key)
        rows[key] = dict(verdict=expected, decision=digest(decision))
    return dict(mode="SIMULATION_ONLY", writes=False, decisions=rows)


if __name__ == "__main__":
    if cli.yodel.ROOT.name != "_assets":
        raise ValueError("INSTALLED_ONLY")
    print(canonical(shadow()).decode())
