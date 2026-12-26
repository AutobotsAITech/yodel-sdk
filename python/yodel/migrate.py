"""Rewrite a policy from an earlier language, and shorten what no longer needs saying.

This reads the text by itself, because the compiler no longer knows the older words.
Comments and layout stay where they are. Whatever can't be rewritten without a
decision is refused, so nothing is lost without a word.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field

from pathlib import Path

from . import Data, canonical, decode, read

TOKEN = re.compile(
    r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/|[A-Za-z_]\w*'
    r"|\$?-?\d+(?:\.\d+)?(?:ms|[smhd])?|=>|[=!<>]=|\S",
    re.S,
)
KINDS = set(
    "goal plan policy strategy fact claim function const record contract decision "
    "connector binding evidence action param requirement".split()
)
# Words that can only start a clause, so an earlier clause ends before them.
CLAUSES = set(
    "allow apply prohibit invariant require prefer track policy budget confirm let "
    "approval acquire authority effect execution requires satisfy".split()
)
METERS = set(
    "elapsed elapsedSeconds steps reads writes contacts disclosures interruptions "
    "spend liability tokens inferenceCost".split()
)
GONE = "\0"


class Manual(ValueError):
    """Something only the author can decide."""


@dataclass
class Token:
    text: str
    start: int
    end: int


@dataclass
class Block:
    """One declaration: its kind, its name and the tokens it covers."""

    kind: str
    name: str
    first: int
    last: int


@dataclass
class Rewrite:
    source: str
    # Names in exports.json that a bare word would refer to, instead of an entity.
    entities: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)
    edits: list[tuple[int, int, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        found = [Token(m[0], *m.span()) for m in TOKEN.finditer(self.source)]
        self.comments = [t for t in found if t.text.startswith(("//", "/*"))]
        self.ts = [t for t in found if not t.text.startswith(("//", "/*"))]
        self.ts.append(Token("", len(self.source), len(self.source)))

    def at(self, i: int) -> str:
        return self.ts[i].text if 0 <= i < len(self.ts) else ""

    def close(self, i: int) -> int:
        """The bracket that closes the one at `i`."""
        pairs = {"{": "}", "(": ")", "[": "]"}
        waiting = [pairs[self.at(i)]]
        while waiting:
            i += 1
            t = self.at(i)
            if not t:
                raise Manual("MIGRATE A bracket is never closed")
            if t in pairs:
                waiting.append(pairs[t])
            elif t == waiting[-1]:
                waiting.pop()
        return i

    def reference(self, i: int) -> int:
        """The last token of a dotted name that starts at `i`."""
        while self.at(i + 1) == ".":
            i += 2
        return i

    def change(self, first: int, last: int, new: str) -> None:
        self.edits.append((self.ts[first].start, self.ts[last].end, new))

    def drop(self, first: int, last: int) -> None:
        self.change(first, last, GONE)

    def text(self, start: int, end: int) -> str:
        """Part of the file with every edit inside it made."""
        inside = [e for e in self.edits if start <= e[0] and e[1] <= end]
        # A wider edit replaces those it covers.
        inside.sort(key=lambda e: (e[0], -e[1]))
        out, at = "", start
        for first, last, new in inside:
            if first >= at:
                out += self.source[at:first] + new
                at = last
        return out + self.source[at:end]

    def blocks(self) -> list[Block]:
        found, i, count = [], 0, len(self.ts) - 1
        while i < count:
            if self.at(i) in "{([":
                i = self.close(i)
            elif self.at(i) in KINDS:
                name = self.at(i + 1)
                if self.at(i) == "binding":
                    name = self.at(self.reference(i + 1))
                found.append(Block(self.at(i), name, i, count - 1))
                if len(found) > 1:
                    found[-2].last = i - 1
                i = self.reference(i + 1)
            i += 1
        return found

    def places(self, b: Block, word: str) -> list[int]:
        """Where a word is used as a clause, not as a name or a field."""
        return [
            i
            for i in range(b.first + 2, b.last + 1)
            if self.at(i) == word and self.at(i - 1) not in (".", ",", "on")
        ]

    def named(self, b: Block, word: str) -> list[int]:
        """The same, for a word that needs the name of something after it."""
        return [
            i for i in self.places(b, word) if re.match(r"[A-Za-z_]", self.at(i + 1))
        ]

    def finish(self) -> str:
        lines = []
        for line in self.text(0, len(self.source)).split("\n"):
            if GONE in line:
                bare = line.replace(GONE, "")
                if not bare.strip():
                    continue
                indent = line[: len(line) - len(line.lstrip(" \t"))]
                line = indent + re.sub(
                    rf"[ \t]*{GONE}(?=[ \t]|$)|{GONE}[ \t]*", "", line.lstrip()
                )
            lines.append(line)
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
        text = re.sub(r"\n\n+(?=[ \t]*\})", "\n", text)
        return re.sub(r"(\{\n)\n+", r"\1", text)


def duration(seconds: str) -> str:
    n = int(seconds)
    unit, size = next(
        (u, k) for u, k in (("h", 3600), ("m", 60), ("s", 1)) if n % k == 0
    )
    return f"{n // size}{unit}"


def budgets(r: Rewrite, b: Block) -> None:
    for i in r.places(b, "budget"):
        if r.at(i + 1) != "{":
            continue
        end, at, kept = r.close(i + 1), i + 2, 0
        while at < end:
            meter, last = r.at(at), at + 2
            while r.at(last + 1) == ".":
                last += 2
            if meter not in METERS:
                r.drop(at, last)
                r.notes.append(
                    f"Left out the budget {meter}, which the language no longer has."
                )
            else:
                kept += 1
                if meter == "elapsedSeconds":
                    if not r.at(at + 2).isdigit():
                        raise Manual(
                            f"MIGRATE Make {r.at(at + 2)} a length of time and write "
                            "it after `elapsed`"
                        )
                    r.change(at, last, f"elapsed: {duration(r.at(at + 2))}")
            at = last + 1
        if not kept:
            r.drop(i, end)


def policies(r: Rewrite, found: list[Block]) -> None:
    """Move each policy into the goal that applies it."""
    known = {b.name: b for b in found if b.kind == "policy"}
    goals = [b for b in found if b.kind == "goal"]
    if known and not goals:
        raise Manual("MIGRATE A policy needs a goal to go into")
    # An approval with a condition can't stand in for one that always applies.
    asking = {
        (a.name, r.at(role))
        for a in found
        if a.kind == "action"
        for i in r.named(a, "approval")
        for role in [r.reference(i + 1 + 2 * (r.at(i + 2) == ":"))]
        if r.at(role + 1) != "when"
    }
    for b in known.values():
        for i in r.named(b, "approval"):
            role = r.reference(i + 1)
            action = r.reference(role + 2)
            pair = (r.at(action), r.at(role))
            if pair not in asking or r.at(action + 1) == "when":
                raise Manual(
                    f"MIGRATE Policy {b.name} asks {pair[1]} before {pair[0]}. Put "
                    "that approval in the action"
                )
            r.drop(i, action)
    for goal in goals:
        name = r.at(goal.first + 3)
        for i in r.places(goal, "apply"):
            last, bodies = i, []
            while r.at(last + 1) not in CLAUSES | {"}"}:
                last = r.reference(last + 1)
                policy = known.get(r.at(last))
                if policy is None:
                    raise Manual(f"MIGRATE There is no policy {r.at(last)}")
                for k in range(policy.first, policy.last):
                    if r.at(k) == "input" and r.at(k - 1) != ".":
                        r.change(k, k, name)
                bodies.append(policy)
            limits = [k for p in bodies for k in r.places(p, "budget")]
            limits += [
                k
                for k in r.places(goal, "budget")
                if sum(
                    goal.first < r.ts.index(t) < k
                    for t in r.ts[goal.first : k]
                    if t.text == "{"
                )
                - sum(1 for t in r.ts[goal.first : k] if t.text == "}")
                == 1
            ]
            if len(limits) > 1:
                raise Manual(
                    f"MIGRATE Goal {goal.name} and its policies set several budgets. "
                    "Put them in one"
                )
            parts = []
            for p in bodies:
                lead = r.source[: r.ts[p.first].start]
                note = re.search(r"((?:^[ \t]*//[^\n]*\n)+)\Z", lead, re.M)
                if note:
                    r.edits.append((note.start(), note.end(), ""))
                    parts += ["    " + n.strip() for n in note[0].strip().split("\n")]
                start = next(k for k in range(p.first, p.last) if r.at(k) == "{")
                body = r.text(r.ts[start].end, r.ts[r.close(start)].start)
                if "\n" in body.strip():
                    parts += body.strip("\n").rstrip().split("\n")
                else:
                    parts.append("    " + body.strip())
            r.change(i, last, "\n".join(parts).strip())
    for b in known.values():
        start = next(k for k in range(b.first, b.last) if r.at(k) == "{")
        r.drop(b.first, r.close(start))


def prohibitions(r: Rewrite, found: list[Block], excluded: set[str]) -> None:
    """Leave out each `prohibit` that holds without it, and refuse the others.

    A goal refuses whatever it doesn't allow. One that allowed a prohibited action
    never let it through, and would now.
    """

    def names(b: Block, word: str) -> dict[str, int]:
        return {r.at(end): i for i in r.named(b, word) for end in [r.reference(i + 1)]}

    known = {b.name: b for b in found if b.kind == "policy"}
    for goal in (b for b in found if b.kind == "goal"):
        owners = [goal]
        for i in r.places(goal, "apply"):
            while r.at(i + 1) not in CLAUSES | {"}"}:
                i = r.reference(i + 1)
                owners += [known[r.at(i)]] if r.at(i) in known else []
        allowed = names(goal, "allow")
        for owner in owners:
            for name in names(owner, "prohibit"):
                if name in allowed and name not in excluded:
                    raise Manual(
                        f"MIGRATE Goal {goal.name} allows {name}, which {owner.kind} "
                        f"{owner.name} prohibits. Take `allow {name}` out"
                    )
    for b in found:
        if b.kind not in ("goal", "policy"):
            continue
        for i in r.named(b, "prohibit"):
            end = r.reference(i + 1)
            r.drop(i, end)
            if (name := r.at(end)) not in excluded:
                r.notes.append(
                    f"Left out `prohibit {name}`, because a goal refuses what it "
                    "doesn't allow. To keep anyone from allowing it later, list it "
                    "under `excluded` in exports.json."
                )


def group(r: Rewrite, i: int, binder: str) -> str:
    """What a requirement asks for between one pair of braces, as a condition."""
    end, parts, choices = r.close(i), [], set()
    i += 1
    while i < end:
        word = r.at(i)
        if word == "need":
            fact = r.reference(i + 1)
            shut = r.close(fact + 1)
            age = r.reference(shut + 2)
            call = r.source[r.ts[i + 1].start : r.ts[shut].end]
            limit = r.source[r.ts[shut + 2].start : r.ts[age].end]
            parts.append(f"fresh({call}, {limit})")
            i = age + 1
        elif word == "satisfy":
            shut = r.close(r.reference(i + 1) + 1)
            parts.append(r.source[r.ts[i + 1].start : r.ts[shut].end])
            i = shut + 1
        elif word == "either":
            branches = []
            while r.at(i) in ("either", "or"):
                branch = group(r, i + 1, binder)
                branches.append(f"({branch})" if " and " in branch else branch)
                i = r.close(i + 1) + 1
            if len(branches) > 1:
                choices.add(len(parts))
            parts.append(" or ".join(branches))
        else:
            raise Manual(f"MIGRATE A requirement can't hold {word}")
    if len(parts) > 1:
        parts = [f"({p})" if n in choices else p for n, p in enumerate(parts)]
    return " and ".join(parts)


def requirements(r: Rewrite, found: list[Block]) -> None:
    for b in found:
        if b.kind == "requirement":
            i = b.first
            binder, start = r.at(i + 3), r.reference(i + 5) + 1
            ty = r.source[r.ts[i + 5].start : r.ts[start - 1].end]
            body = group(r, start, binder)
            r.change(
                i,
                r.close(start),
                f"function {b.name}({binder}: {ty}) {{\n    {body}\n}}",
            )
        for i in r.named(b, "satisfy") if b.kind == "action" else []:
            r.change(i, i, "require")


def approvals(r: Rewrite, b: Block) -> None:
    count = 0
    for i in r.places(b, "bind"):
        word = r.at(i + 1)
        if word == "all":
            r.drop(i, i + 1)
        elif word == "contract" and re.match(r"[A-Za-z_]", r.at(i + 2)):
            r.change(i, i + 1, "bind")
        elif word == "material":
            count += 1
            name = f"{b.name}Terms{count if count > 1 else ''}"
            end = r.close(i + 2)
            colon = next(k for k in range(b.first, b.last) if r.at(k) == ":")
            ty = r.source[r.ts[colon + 1].start : r.ts[r.reference(colon + 1)].end]
            body = r.source[r.ts[i + 2].start : r.ts[end].end]
            body = re.sub(
                r"\n[ \t]*(?=[^\s}])", "\n    ", re.sub(r"\n[ \t]*\}$", "\n}", body)
            )
            r.change(i, end, f"bind {name}")
            before = f"contract {name} version 1 for {r.at(colon - 1)}: {ty} {body}\n"
            at = r.ts[b.first].start
            r.edits.append((at, at, before + ("" if count > 1 else "")))
    for i in r.places(b, "uses"):
        if r.at(i + 1) == "1":
            r.drop(i, i + 1)


def action(r: Rewrite, b: Block) -> None:
    body = next(k for k in range(b.first, b.last) if r.at(k) == "{")
    for i in range(b.first, body):
        if r.at(i) == "observes":
            r.drop(i, body - 1)
            break
    for word in ("effect", "execution"):
        for i in r.places(b, word):
            if r.at(i + 1) == "{":
                end = r.close(i + 1)
                if "hold" in (r.at(k) for k in range(i, end)):
                    raise Manual(
                        f"MIGRATE Action {b.name} holds an unknown outcome for a "
                        "person. Every write is reconciled now, so have the "
                        "application stop there, then leave `execution` out"
                    )
                r.drop(i, end)
    for word in ("authority", "requires"):
        for i in r.named(b, word):
            r.drop(i, r.reference(i + 1))
    for i in r.named(b, "confirm"):
        at = r.reference(i + 1)
        if r.at(at + 1) == ":":
            at = r.reference(at + 2)
        if r.at(at + 1) == "(":
            end = r.close(at + 1)
            if r.at(end + 1) in ("and", "or", "when"):
                raise Manual(
                    f"MIGRATE Action {b.name} confirms more than evidence. Move the "
                    "rest into the evidence"
                )
            r.drop(at + 1, end)
        elif r.at(at + 1) not in CLAUSES | {"}", "because"}:
            raise Manual(f"MIGRATE Action {b.name} has to confirm evidence alone")
    approvals(r, b)


def rewrite(source: str, exports: Data | None = None) -> tuple[str, list[str]]:
    """The same policy in this compiler's language, and what its author should know."""
    ex = exports or {}
    taken = {k for part in ("records", "enums", "aliases") for k in ex.get(part, {})}
    taken |= set(ex.get("nominalIds", []))
    r = Rewrite(source, set(ex.get("entities", [])) - taken)
    if r.at(0) == "language" and r.at(1) in ("2.0", "1.0"):
        r.change(1, 1, "2.1")
    found = r.blocks()
    functions = {b.name for b in found if b.kind == "function"}
    for i, t in enumerate(r.ts):
        inner = r.at(i + 2)
        if t.text == "EntityRef" and r.at(i + 3) == ">" and inner in r.entities:
            r.change(i, i + 3, inner)
        called = r.at(i + 1) == "(" and r.at(i - 1) not in (".", "function")
        if not called or t.text in functions:
            continue
        if t.text in ("known", "present"):
            end = r.close(i + 1)
            r.change(i, i + 1, "(")
            r.change(end, end, " is known)")
        elif t.text in ("value", "verified", "complete"):
            raise Manual(
                f"MIGRATE There is no {t.text}(...) any more. "
                + (
                    "Check that the value `is known`, or use `else`"
                    if t.text == "value"
                    else "Read the field itself, or leave the rule out"
                )
            )
    prohibitions(r, found, set(ex.get("excluded", [])))
    for b in found:
        if b.kind in ("goal", "policy", "plan"):
            budgets(r, b)
        if b.kind in ("goal", "policy"):
            for i in r.places(b, "invariant"):
                r.change(i, i, "require")
            for i in r.named(b, "track"):
                r.drop(i, r.reference(i + 1))
        if b.kind == "goal":
            proofs = r.places(b, "confirm")
            plain = [
                i
                for i in proofs
                if [r.at(k) for k in range(i, i + 5)]
                == ["confirm", "history", ".", "verified", "}"]
            ]
            if len(proofs) == 1 and plain:
                r.drop(plain[0], plain[0] + 3)
        elif b.kind == "evidence":
            for i in r.places(b, "confirm"):
                r.change(i, i, "require")
        elif b.kind == "action":
            action(r, b)
        elif b.kind in ("connector", "binding"):
            start = next(k for k in range(b.first, b.last) if r.at(k) == "{")
            r.drop(b.first, r.close(start))
        elif b.kind == "param" and r.at(b.first + 2) == ":":
            r.drop(b.first + 2, r.reference(b.first + 3))
        elif b.kind == "decision":
            for i in range(b.first, b.last):
                if r.at(i) == "exclusive" and r.at(i + 1) == "{":
                    r.drop(i, i)
                    r.notes.append(
                        f"Decision {b.name} was exclusive. The compiler now only warns "
                        "where two of its rows overlap."
                    )
                if r.at(i) == "waits" and r.at(i + 2) == "until":
                    raise Manual(
                        f"MIGRATE Decision {b.name} waits. Compare the time in a row "
                        "of its own"
                    )
        elif b.kind == "record":
            fields(r, b)
    requirements(r, found)
    policies(r, found)
    return r.finish(), r.notes


def fields(r: Rewrite, b: Block) -> None:
    for i in range(b.first + 3, b.last):
        after = r.at(i + 1)
        if r.at(i - 1) == "." or not re.match(r"[A-Za-z_0-9]", after):
            continue
        if r.at(i) == "source" and re.match("[A-Z]", after):
            r.drop(i, r.reference(i + 1))
        elif r.at(i) == "trust" and after == "model":
            raise Manual(
                f"MIGRATE In record {b.name}, write `uses [ranking]` for a field that "
                "a model filled in"
            )
        elif r.at(i) == "freshness" and after[0].isdigit():
            raise Manual(
                f"MIGRATE In record {b.name}, give the fact an age in place of "
                "`freshness`"
            )


def exports(root: Path) -> tuple[bytes, bytes] | None:
    """The project's exports and lock without what the language no longer has.

    Only exports that somebody has locked as they are can be locked again here.
    """
    from .project import pins

    raw, lock = read(root, "exports.json"), decode(read(root, "yodel.lock"))
    ex = decode(raw)
    name = ex.get("module")
    if lock.get(name, {}).get("rawDigest") != hashlib.sha256(raw).hexdigest() or ex.get(
        "dependencies"
    ):
        return None
    reads = ex.get("readActions", {}).values()
    old = "authorities" in ex or any("authority" in a for a in reads)
    ex.pop("authorities", None)
    for a in reads:
        a.pop("authority", None)
    if old:
        raw = (
            json.dumps(ex, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        ).encode()
    new = pins(lambda _: raw)
    return None if new == lock else (raw, canonical(new) + b"\n")
