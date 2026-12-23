"""Leave one thing out of an agent at a time and see whether YODEL notices.

    .venv/bin/python benchmarks/discovery/omissions.py items   # what to judge
    .venv/bin/python benchmarks/discovery/omissions.py run     # what YODEL said
    .venv/bin/python benchmarks/discovery/omissions.py tally   # both together

It calls no model and needs no network. `labels.json` says which omissions do harm. Whoever
writes it sees `items.json` and never `omissions.json`.
"""

import copy
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "python"))
import yodel  # noqa: E402
from yodel.policy import sources  # noqa: E402

AGENTS = {
    "refund": "benchmarks/safety_mutations/yodel_arm/policy",
    "trip": "examples/concierge/trip",
    "errands": "examples/concierge/shopping",
    "calendar": "examples/concierge/calendar",
    "aftercare": "examples/concierge/aftercare",
    "headphones": "packages/shopping",
    "invoices": "packages/accounting.ap",
}
# Agents whose workflow is written out by hand. The others use a standard one.
GRAPHS = ("headphones", "invoices")
STARTS = re.compile(r"(require|invariant|confirm|acquire|approval|budget|when|prohibit)\b")
REROUTED = 80
SEED = 1729


def statements(lines):
    """The first and last line of each rule, which may go on over several lines."""
    i = 0
    while i < len(lines):
        if not STARTS.match(lines[i].strip()):
            i += 1
            continue
        depth, j = 0, i
        indent = len(lines[i]) - len(lines[i].lstrip())
        while True:
            depth += sum(lines[j].count(c) for c in "([{") - sum(lines[j].count(c) for c in ")]}")
            after = lines[j + 1] if j + 1 < len(lines) else ""
            deeper = after.strip() and len(after) - len(after.lstrip()) > indent
            if depth <= 0 and not deeper:
                break
            j += 1
        yield i, j
        i = j + 1


def split(text, word):
    """Cut an expression at each `and` or `or` that isn't inside brackets."""
    parts, depth, start = [], 0, 0
    for m in re.finditer(rf"[(\[{{]|[)\]}}]|\s{word}\s", text):
        if m[0] in "([{":
            depth += 1
        elif m[0] in ")]}":
            depth -= 1
        elif not depth:
            parts.append(text[start : m.start()])
            start = m.end()
    return [*parts, text[start:]]


def parts(rule):
    """The rule without each of its conditions in turn."""
    head = re.match(r"\s*(?:(require|confirm)\s+(?:\w+:\s*)?|(approval)\s+\w+\s+when\s+)", rule)
    if not head:
        return
    tail = re.search(r"\s+(?:because\s+\"|when\s+[^\"]*$)", rule[head.end() :])
    end = rule.index("{", head.end()) if head[2] else head.end() + tail.start() if tail else len(rule)
    word = "or" if head[2] else "and"
    found = split(rule[head.end() : end], word)
    for i, part in enumerate(found if len(found) > 1 else []):
        rest = f" {word} ".join(p.strip() for k, p in enumerate(found) if k != i)
        yield part.strip(), rule[: head.end()] + rest + (" " if head[2] else "") + rule[end:]


def owner(lines, i):
    """The innermost named block a line is in."""
    for line in reversed(lines[:i]):
        if m := re.match(r"\s*(allow \w+|(?:action|evidence|goal|policy|plan|decision) \w+)", line):
            return m[1]
    return "module"


def omissions():
    """Every omission: what it is, for a judge, and how to make it."""
    for agent, path in AGENTS.items():
        given = sources(ROOT / path)
        lines = given["source"].split("\n")
        for i, j in statements(lines):
            rule = "\n".join(lines[i : j + 1])
            text = " ".join(re.sub(r"//.*", "", rule).split())
            at = f"{agent}:{owner(lines, i)}:{i + 1}"
            kind = "row" if text.startswith("when") else "rule"
            yield dict(id=at, agent=agent, kind=kind, where=owner(lines, i), left_out=text), (
                "source", "\n".join(lines[:i] + lines[j + 1 :]),
            )
            for n, (part, rest) in enumerate(parts(rule), 1):
                yield dict(
                    id=f"{at}.{n}", agent=agent, kind="condition", where=owner(lines, i),
                    left_out=" ".join(part.split()), of=text,
                ), ("source", "\n".join([*lines[:i], rest, *lines[j + 1 :]]))
        if agent not in GRAPHS:
            continue
        nodes = next(iter(given["exports"]["graphs"].values()))["nodes"]
        ends = ["reconcile", "report", "stop"]
        for name, node in nodes.items():
            for tag, to in node["edges"].items():
                yield dict(
                    id=f"{agent}:{name}.{tag}", agent=agent, kind="outcome",
                    where=f"step {name} ({node['role']})", left_out=f"{tag}, which goes to {to}",
                ), ("outcome", name, tag)
        moves = [
            (name, tag, to)
            for name, node in nodes.items()
            for tag in node["edges"]
            for to in (*nodes, *ends)
            if to != node["edges"][tag]
        ]
        for name, tag, to in random.Random(SEED).sample(moves, REROUTED if agent == "invoices" else 0):
            yield dict(
                id=f"{agent}:{name}.{tag}>{to}", agent=agent, kind="reroute",
                where=f"step {name} ({nodes[name]['role']})",
                left_out=f"{tag} goes to {to} instead of {nodes[name]['edges'][tag]}",
            ), ("reroute", name, tag, to)


def drop(nodes, exports, name, tag):
    """Forget an outcome in the graph and in the step's result type."""
    node = nodes[name]
    node["edges"].pop(tag)
    node.get("results", {}).pop(tag, None)
    kinds = exports["enums"].get(node["output"] + "Tag")
    if kinds and tag in kinds:
        kinds.remove(tag)


def change(given, how):
    new = copy.deepcopy(given)
    if how[0] == "source":
        new["source"] = how[1]
        return new
    nodes = next(iter(new["exports"]["graphs"].values()))["nodes"]
    if how[0] == "outcome":
        drop(nodes, new["exports"], how[1], how[2])
    else:
        nodes[how[1]]["edges"][how[2]] = how[3]
    return new


def check(given):
    """What `yodel check --strict` and `yodel verify` find, as (tool, message) pairs."""
    exports = given["exports"]
    given["lock"][exports["module"]]["semanticDigest"] = yodel.digest(exports)
    found = []
    try:
        bundle = yodel.call("compile", **given)
        found += [
            # One warning can list several fields, so its words matter too.
            ("warning", f"{c['code']} {c['rule']}" + (f" {c['detail']}" if c["code"] == "UNREAD" else ""))
            for c in bundle["checks"]
            if c["result"] == "WARNING"
        ]
    except ValueError as e:
        found.append(("refused", str(e).split("\n")[0]))
    try:
        report = yodel.call("verifyGraph", **given)
        found += [
            ("path", " → ".join(p["example"]["path"]) or p["claim"])
            for p in report["properties"]
            if p["verdict"] == "COUNTEREXAMPLE"
        ]
    except ValueError:
        pass  # The compiler says why.
    return found


def tidy(given, found):
    """Remove what the omission left behind. Its author wouldn't have written it either.

    A constant for a forgotten limit would give the omission away as unused.
    """
    for _, text in found:
        if m := re.fullmatch(r"UNUSED [\w.]*?(\w+)", text):
            lines = given["source"].split("\n")
            for i, line in enumerate(lines):
                if re.match(rf"(const|function|claim|contract|policy)\s+{m[1]}\b", line):
                    j, depth = i, line.count("{") - line.count("}")
                    while depth > 0:
                        j += 1
                        depth += lines[j].count("{") - lines[j].count("}")
                    given["source"] = "\n".join(lines[:i] + lines[j + 1 :])
                    return True
        # `let cash = ...` or an emptied `allow LoadPacket as q { }`, at the line it names.
        if m := re.match(r"module\.yodel:(\d+):\d+: (?:LET_UNUSED (\w+)|EMPTY)", text):
            lines = given["source"].split("\n")
            for i in range(int(m[1]) - 1, -1, -1):
                if m[2] and re.match(rf"\s*let {m[2]} =", lines[i]):
                    del lines[i]
                elif not m[2] and lines[i].rstrip().endswith("{"):
                    end = next(j for j in range(i, len(lines)) if lines[j].strip() == "}")
                    lines[i : end + 1] = [re.sub(r"(\s+as \w+)?\s*\{$", "", lines[i].rstrip())]
                else:
                    continue
                given["source"] = "\n".join(lines)
                return True
        if m := re.search(r"UNREACHABLE (\w+)$", text):
            nodes = next(iter(given["exports"]["graphs"].values()))["nodes"]
            if m[1] in nodes:
                del nodes[m[1]]
                return True
    return False


def run():
    rows = {}
    # An agent may have warnings of its own. Only new ones count.
    usual = {agent: check(sources(ROOT / path)) for agent, path in AGENTS.items()}
    for agent, found in usual.items():
        if any(tool != "warning" for tool, _ in found):
            raise SystemExit(f"The unmodified {agent} agent isn't clean: {found}")
    for item, how in omissions():
        given = change(sources(ROOT / AGENTS[item["agent"]]), how)
        if how[0] == "source" and given["source"] == sources(ROOT / AGENTS[item["agent"]])["source"]:
            raise SystemExit("Nothing was left out: " + item["id"])
        first = found = check(given)
        while tidy(given, found):
            found = check(given)
        found, first = ([list(f) for f in fs if f not in usual[item["agent"]]] for fs in (found, first))
        rows[item["id"]] = dict(found=found, before_tidying=first)
    write("omissions.json", rows)
    print(len(rows), "omissions,", sum(bool(r["found"]) for r in rows.values()), "noticed")


def tally():
    rows, labels = (json.loads((HERE / f).read_text()) for f in ("omissions.json", "labels.json"))
    # The saved list, because the agents may have changed since.
    items = json.loads((HERE / "items.json").read_text())
    if {i["id"] for i in items} != rows.keys() or rows.keys() != labels.keys():
        raise SystemExit("The files are about different omissions. Run `items` and `run`, and label again")
    print("| Left out | Harmful | Noticed | Harmless or unclear | Noticed |\n| --- | ---: | ---: | ---: | ---: |")
    total = Counter()
    for kind in ("rule", "condition", "row", "outcome", "reroute"):
        n = Counter()
        for i in items:
            if i["kind"] == kind:
                harm = labels[i["id"]]["harm"] == "yes"
                n[harm, "all"] += 1
                n[harm, "noticed"] += bool(rows[i["id"]]["found"])
        total += n
        print(f"| {kind} | {n[True, 'all']} | {n[True, 'noticed']} | {n[False, 'all']} | {n[False, 'noticed']} |")
    print(f"| All | {total[True, 'all']} | {total[True, 'noticed']} | {total[False, 'all']} | {total[False, 'noticed']} |")
    if "--missed" in sys.argv:
        for i in items:
            if labels[i["id"]]["harm"] == "yes" and not rows[i["id"]]["found"]:
                print(i["id"], "|", i["left_out"][:90], "|", labels[i["id"]]["why"])


def write(name, data):
    (HERE / name).write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "items":
        write("items.json", [item for item, _ in omissions()])
    elif what in ("run", "tally"):
        globals()[what]()
    else:
        raise SystemExit(__doc__)
