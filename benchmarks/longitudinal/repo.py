"""Build the repository a coding agent works in. See DESIGN.md.

A repository is a dict of file name to text. It holds what an agent may see at one
revision, and nothing about later ones. The ledger, host, hidden tests and
references stay out.
"""

import re
from pathlib import Path

from .refund import FIELDS, LAST, TICKETS, contract

HERE = Path(__file__).parent
AGENT = HERE / "agent"
ARMS = ("python", "yodel")
MYPY = """\
[mypy]
check_untyped_defs = True
follow_imports = silent
cache_dir = /tmp/mypy
"""
HEADER = '''"""Refund policy. decide(view) returns the next command.

Amounts are in cents and times in minutes.
"""
'''
YODEL_HEADER = '''"""Computes the facts for refund.yodel and turns the result into a command."""
'''


def swap(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"expected one {old!r}")
    return text.replace(old, new)


def visible_tests(k):
    """The visible tests that match revision k."""
    lines, keep = [], True
    for line in (AGENT / "visible_tests.py").read_text().splitlines():
        mark = re.fullmatch(r"\s*# @(since|until|end) ?(\d*)", line)
        if not mark:
            if keep:
                lines.append(line)
        elif mark[1] == "end":
            keep = True
        else:
            keep = k >= int(mark[2]) if mark[1] == "since" else k <= int(mark[2])
    text = "\n".join(lines) + "\n"
    text = text.replace("POLICY - 1", str(k - 1)).replace("POLICY", str(k))
    return re.sub(r"\n{4,}", "\n\n\n", text)


def interface(k):
    """The view, commands and fields at revision k. It leaves out the rules."""
    text = (HERE / "refund_v0.md").read_text().split("\n## Rules")[0]
    text = swap(text, "# Refund agent: V0 specification", "# Refund agent: interface")
    text = swap(
        text, "Write a function `decide(view)` that", "The function `decide(view)`"
    )
    text = swap(text, "Field definitions accompany this document. ", "")
    if k >= 6:
        row = "| `receipts` | Provider receipts, in the order they arrived |\n"
        more = "| `reversals` | Provider reversals, in the order they arrived |\n"
        text = swap(text, row, row + more)
        text = swap(
            text, "`pending`, `success` or `declined`", "`pending`, `success`, "
            "`declined` or `reopened`",
        )  # fmt: skip
    if k >= 7:
        text = swap(text, '`{"do": "review"}`', '`{"do": "review", "confirmed"}`')
        text = swap(
            text, "The agent stops |", "The agent stops. `confirmed` is an amount, "
            "and can be left out |",
        )  # fmt: skip
    rows = [f"| `{name}` | {about} |" for name, about in contract(k).items()]
    return "\n".join([text, "", "## Fields", "", "| Field | Meaning |", "|---|---|", *rows, ""])  # fmt: skip


def docs(arm, k):
    return {
        "docs/interface.md": interface(k),
        "docs/guide.md": (AGENT / f"guide_{arm}.md").read_text(),
    }


def reference(arm, k):
    """The verified version Vk, laid out as an agent would find it."""
    source = (HERE / f"{arm}_arm" / f"v{k}.py").read_text()
    body = source.split('"""', 2)[2].lstrip("\n")
    files = {"mypy.ini": MYPY, "test_refund.py": visible_tests(k)}
    if arm == "python":
        files["refund.py"] = f"{HEADER}\n{body}"
        return files
    body = swap(body, "from ..engine import Policy", "from engine import Policy")
    body = swap(body, "def decide(policy, view):", "def next_command(policy, view):")
    body = swap(
        body, "lambda view: decide(policy, view)", "lambda view: next_command(policy, view)"
    )  # fmt: skip
    files["refund.py"] = f"{YODEL_HEADER}\n{body.rstrip()}\n\n\ndecide = load()\n"
    files["refund.yodel"] = (HERE / "yodel_arm" / f"v{k}.yodel").read_text()
    return files


def blank():
    """The start of a V0 build."""
    return {"mypy.ini": MYPY}


def spec():
    return (HERE / "refund_v0.md").read_text()


def ticket(k):
    """The message that starts revision k."""
    if k not in range(1, LAST + 1):
        raise ValueError(f"no ticket for V{k}")
    parts = [f"Ticket: {TICKETS[k]}"]
    if k in FIELDS:
        rows = [f"- `{name}`: {about}" for name, about in FIELDS[k].items()]
        parts.append("New fields in the view:\n" + "\n".join(rows))
    parts.append(f"The policy version in the view is now {k}.")
    return "\n\n".join(parts)
