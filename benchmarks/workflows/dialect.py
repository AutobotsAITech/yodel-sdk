"""The policy syntax the recorded sessions were prompted with.

Prompts and recorded answers stay byte for byte as they were, so their scores can
be reproduced. This rewrites the forms the language has since dropped into
their exact equivalents. `yodel migrate` does the same for a project that is older than
language 2.1. Any other difference still fails to compile.
"""

import re

from yodel.migrate import rewrite

CLAIM = re.compile(
    r"scope\s+tenant\s+identity\s+canonical\s+conflicts\s+overlap"
    r"\s+(suppress\s+\w+)\s+onUnknown\s+retain\b"
)
SCOPE = re.compile(r"(\bpolicy\s+\w+\s+)(scope\s+\w+)")
PATH = r"\w+(?:\.\w+)+"
BIND = re.compile(rf"\bbind\s+{PATH}(?:\s+bind\s+{PATH})*")

# A submission chose what happens to an unknown outcome. The host plays that part now.
HOLD = re.compile(r"(\bonUnknown\s+)hold\b")


def holds(source):
    return bool(HOLD.search(source))


def modern(source):
    source = CLAIM.sub(lambda m: m[1].ljust(len(m[0])), source)
    source = SCOPE.sub(lambda m: m[1] + " " * len(m[2]), source)
    source = HOLD.sub(lambda m: m[1] + "reconcile", source)
    return rewrite(BIND.sub(lambda m: "bind all".ljust(len(m[0])), source))[0]


def check_bindings(source, fields):
    """A listed path had to name a field of the proposal, once per approval."""
    for clause in BIND.finditer(source):
        paths = re.findall(PATH, clause[0])
        if len(set(paths)) != len(paths):
            raise ValueError("DUPLICATE")
        for path in paths:
            if path.split(".")[1] not in fields:
                raise ValueError(f"FIELD {path}")
