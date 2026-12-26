"""Wrap long lines in a policy. Nothing else moves, and no rule changes."""

import re

from . import Data, call

WIDTH = 100
STEP = "    "
# A string, a comment, or one other character.
PIECE = re.compile(r'"(?:[^"\\]|\\.)*"|//.*|/\*.*?\*/|.')


def marks(line: str) -> list[tuple[int, int, str]]:
    """Each character outside strings and comments: its place, depth and itself."""
    found, depth = [], 0
    for piece in PIECE.finditer(line):
        text = piece[0]
        if len(text) > 1:
            # Something is here, but there is nothing in it to break at.
            found.append((piece.start(), depth, "\0"))
            continue
        if text in ")}]":
            depth -= 1
        found.append((piece.start(), depth, text))
        if text in "({[":
            depth += 1
    return found


def places(line: str, word: str) -> list[int]:
    """Where a word stands by itself, outside any brackets."""
    plain = [" "] * len(line)
    for at, depth, char in marks(line):
        plain[at] = char if depth == 0 else "\0"
    body = "".join(plain)
    start = len(line) - len(line.lstrip())
    return [m.start() for m in re.finditer(rf"\b{word}\b", body) if m.start() > start]


def wrap(line: str) -> list[str]:
    """One line as several that each fit, if there is a good place to break it."""
    if len(line) <= WIDTH or "//" in line or "/*" in line:
        return [line]
    indent = line[: len(line) - len(line.lstrip())]
    # A block on one line gets lines of its own.
    opened = [at for at, depth, c in marks(line) if c == "{" and depth == 0]
    if opened and line.endswith("}"):
        head, body = line[: opened[-1] + 1], line[opened[-1] + 1 : -1].strip()
        if body:
            return [*wrap(head), *wrap(indent + STEP + body), indent + "}"]
    for word in ("because", "when"):
        if found := places(line, word):
            at = found[-1]
            rest = indent + STEP + line[at:].strip()
            return [
                *wrap(line[:at].rstrip()),
                *([rest] if word == "because" else wrap(rest)),
            ]
    joins = sorted(places(line, "and") + places(line, "or"))
    fitting = [at for at in joins if at <= WIDTH]
    if not joins:
        return [line]
    at = fitting[-1] if fitting else joins[0]
    deeper = indent if line.lstrip().startswith(("and ", "or ")) else indent + STEP
    return [line[:at].rstrip(), *wrap(deeper + line[at:].strip())]


def tidy(source: str) -> str:
    """The same policy with long lines wrapped and no spaces at the end of a line."""
    lines: list[str] = []
    comment = False
    for line in source.splitlines():
        inside = comment
        # A block comment keeps the shape its author gave it.
        for piece in re.finditer(r'"(?:[^"\\]|\\.)*"|//.*|/\*|\*/', line):
            if piece[0] == "/*" or piece[0] == "*/":
                comment = piece[0] == "/*"
        lines += [line.rstrip()] if inside or comment else wrap(line.rstrip())
    return "\n".join(lines).rstrip() + "\n"


def check(found: Data, new: str) -> None:
    """Refuse a layout that reads as another policy. That would be a bug here."""
    parts = {k: found[k] for k in ("module", "file")}
    includes = found.get("includes", {})
    old, now = (
        call("parse", source=s, includes=includes, **parts)
        for s in (found["source"], new)
    )
    for part in ("language", "imports", "decls", "messages", "unasked", "mixed"):
        if old.get(part) != now.get(part):
            raise ValueError(f"LAYOUT The {part} would change, so nothing was written")
