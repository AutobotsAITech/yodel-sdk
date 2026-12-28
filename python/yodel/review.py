"""Explain a policy change rule by rule, and say which way each one moves."""

import copy
import re
from decimal import Decimal
from typing import Any

from . import Data, call

LOOSER, TIGHTER, UNCLEAR = "looser", "tighter", "unclear"
# A rule was renamed, or says something else to a customer. It decides the same.
WORDING = "wording"
FLIP = {LOOSER: TIGHTER, TIGHTER: LOOSER, UNCLEAR: UNCLEAR}
COMMENT = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/', re.S)


def truth_table() -> str:
    """Render the actual expression algebra, separate from host and source faults."""
    table = call("truth")["table"]
    return "\n".join(
        ["| A | B | AND | OR | NOT A |", "|---|---|---|---|---|"]
        + [
            "| " + " | ".join(row[k] for k in ("a", "b", "and", "or", "not")) + " |"
            for row in table
        ]
    )


class Side:
    """One version of a policy, with the text of each of its rules."""

    def __init__(
        self,
        bundle: Data,
        source: str,
        exports: Data,
        includes: dict[str, str] | None = None,
    ):
        self.decls: Data = bundle["semantic"]["decls"]
        self.semantic: Data = bundle["semantic"]
        self.fields: Data = bundle.get("fields", {})
        self.spans: Data = bundle["sourceMap"]
        self.messages: Data = bundle.get("messages", {})
        self.unasked: Data = bundle.get("unasked", {})
        self.parameters: Data = bundle["semantic"].get("parameters", {})
        self.origins: Data = bundle.get("parameterSources", {})
        if "SingleItemPurchase" in source:
            source = call("expand", source=source)["source"]
        self.source = source.encode()
        self.includes = {k: v.encode() for k, v in (includes or {}).items()}
        self.exports = exports

    def text(self, rule: str) -> str:
        if rule not in self.spans:
            return ""
        span = self.spans[rule]
        source = self.includes.get(span.get("file", ""), self.source)
        raw = source[int(span["start"]) : int(span["end"])].decode()
        plain = COMMENT.sub(lambda m: m[0] if m[0][0] == '"' else " ", raw)
        return " ".join(plain.split())

    def definition(self, id: str) -> str:
        """The text of a definition, with what a parameter comes to in this project."""
        text = self.text(id)
        if id not in self.parameters:
            return text
        p, origin = self.parameters[id], self.origins[id]
        where = "set in yodel.toml" if origin["source"] == "override" else "the default"
        return f"{text} is {shown(p['type'], p['value'])}, {where}"

    def value(self, e: list[Any]) -> Decimal | None:
        """A literal amount, looking through named constants."""
        if e[1] == "lit" and e[0] in ("Int64", "Decimal", "USD", "Duration"):
            return Decimal(e[2])
        if e[1] == "const":
            name = e[2].removeprefix(self.exports["module"] + ".")
            if name in self.exports["constants"]:
                kind, value = self.exports["constants"][name]
                return self.value([kind, "lit", value])
            own = self.decls.get(e[2], {})
            if "value" in own:
                return self.value(own["value"])
        return None


def ages(e: Any, side: Side, found: list[Decimal]) -> Any:
    """Take the age out of each `fresh` call, so the rest can be compared."""
    if not isinstance(e, list):
        return e
    if len(e) == 4 and e[1] == "call" and e[2] == "builtin.fresh":
        limit = side.value(e[3][1])
        if limit is not None:
            found.append(limit)
            return [e[0], e[1], e[2], [ages(e[3][0], side, found), None]]
    return [ages(x, side, found) for x in e]


class Review:
    def __init__(self, old: Side, new: Side):
        self.old, self.new = old, new
        self.rows: list[Data] = []
        # The new ID of each rule that kept its meaning or moved.
        self.pairs: dict[str, str] = {}
        goal = next(id for id, d in new.decls.items() if d["kind"] == "goal")
        self.module = goal.rsplit(".", 1)[0]

    def add(self, rule: str, effect: str, old: str, new: str) -> None:
        row: Data = dict(rule=rule, effect=effect, old=old, new=new)
        if old and old == new:
            # The rule reads the same, so something it is built from moved.
            row["because"] = self.definitions(old)
        self.rows.append(row)

    def definitions(self, text: str) -> list[list[str]]:
        """Functions, constants and contracts that changed, as old and new text."""
        found, waiting = [], [text]
        ids = (self.old.spans.keys() | self.new.spans.keys()) - (
            self.old.decls.keys() | self.new.decls.keys()
        )
        ids = {id for id in ids if ".".join(id.split(".")[:-1]) == self.module}
        while waiting:
            text = waiting.pop()
            for id in sorted(ids):
                if re.search(rf"\b{id.rsplit('.', 1)[1]}\b", text):
                    ids.remove(id)
                    pair = [self.old.definition(id), self.new.definition(id)]
                    waiting += pair
                    if pair[0] != pair[1]:
                        found.append(pair)
        return found

    def condition(self, old: list[Any], new: list[Any]) -> str:
        """Which way a requirement moves. Letting more through is looser."""
        before: list[Decimal] = []
        after: list[Decimal] = []
        same = ages(old, self.old, before) == ages(new, self.new, after)
        if same and before and len(before) == len(after):
            if all(a <= b for a, b in zip(before, after)):
                return LOOSER
            if all(a >= b for a, b in zip(before, after)):
                return TIGHTER
            return UNCLEAR
        moved = call("compare", exports=self.new.exports, old=old, new=new)
        if moved["losses"] is False and moved["gains"]:
            return LOOSER
        if moved["gains"] is False and moved["losses"]:
            return TIGHTER
        return UNCLEAR

    def limits(self, id: str, old: Data, new: Data, start: str = "") -> None:
        for meter in sorted(old.keys() | new.keys()):
            rule = f"{start or id}.budget.{meter}"
            a, b = old.get(meter), new.get(meter)
            if a == b:
                continue
            if a is None or b is None:
                effect = TIGHTER if a is None else LOOSER
            else:
                x, y = self.old.value(a), self.new.value(b)
                known = x is not None and y is not None and x != y
                effect = (LOOSER if y > x else TIGHTER) if known else UNCLEAR  # type: ignore[operator]
            self.add(rule, effect, self.old.text(rule), self.new.text(rule))

    def rules(self, old: list[Any], new: list[Any], effect: str | None = None) -> None:
        """Pair rules by what they say, since adding one renumbers the rest."""
        a, b = list(old), list(new)
        for rule in old:
            twin = next((r for r in b if r[1] == rule[1]), None)
            if twin:
                a.remove(rule)
                b.remove(twin)
                self.pairs[rule[0]] = twin[0]

        def about(e: Any) -> set[str]:
            if not isinstance(e, list):
                return set()
            if len(e) == 3 and e[1] in ("path", "const"):
                return {e[2]} if e[1] == "path" else set()
            called = {e[2]} if len(e) == 4 and e[1] == "call" else set()
            return called.union(*map(about, e))

        for rule in a:
            fields = about(rule[1])
            near = [r for r in b if fields <= about(r[1]) or fields >= about(r[1])]
            near.sort(key=lambda r: len(about(r[1]) ^ fields))
            if near and (fields & about(near[0][1]) or not fields):
                twin = near[0]
                b.remove(twin)
                self.pairs[rule[0]] = twin[0]
                self.add(
                    twin[0],
                    effect or self.condition(rule[1], twin[1]),
                    self.old.text(rule[0]),
                    self.new.text(twin[0]),
                )
            else:
                self.add(rule[0], effect or LOOSER, self.old.text(rule[0]), "")
        for rule in b:
            self.add(rule[0], effect or TIGHTER, "", self.new.text(rule[0]))

    def names(self, id: str, what: str, old: Any, new: Any, added: str) -> None:
        """Compare two lists of names, such as the effects of an action."""
        for name in sorted({*old} ^ {*new}):
            gone = name in old
            line = f"{what} {name.rsplit('.', 1)[-1]}"
            effect = FLIP[added] if gone else added
            self.add(id, effect, line if gone else "", "" if gone else line)

    def approvals(self, id: str, old: list[Data], new: list[Data]) -> None:
        for role in sorted({a["role"] for a in [*old, *new]}):
            before = [(i, a) for i, a in enumerate(old, 1) if a["role"] == role]
            after = [(i, a) for i, a in enumerate(new, 1) if a["role"] == role]
            for n in range(max(len(before), len(after))):
                (i, a) = before[n] if n < len(before) else (0, {})
                (j, b) = after[n] if n < len(after) else (0, {})
                was, now = approval(id, i, a), approval(id, j, b)
                if a and b:
                    self.pairs[was] = now
                if unnamed(a) == unnamed(b):
                    continue
                texts = (self.old.text(was), self.new.text(now))
                effects = set()
                if not a or not b:
                    effects = {LOOSER if a else TIGHTER}
                else:
                    if a["when"] != b["when"]:
                        effects.add(FLIP[self.condition(a["when"], b["when"])])
                    if a["expires"] != b["expires"]:
                        x, y = (
                            self.old.value(a["expires"]),
                            self.new.value(b["expires"]),
                        )
                        known = x is not None and y is not None
                        longer = known and y > x  # type: ignore[operator]
                        effects.add(
                            (LOOSER if longer else TIGHTER) if known else UNCLEAR
                        )
                    if a.get("contract") != b.get("contract"):
                        # Naming terms covers fewer fields, and outlives other rules.
                        if "contract" in a and "contract" in b:
                            effects.add(UNCLEAR)
                        else:
                            effects.add(LOOSER if "contract" in b else TIGHTER)
                    elif a["bind"] != b["bind"]:
                        less, more = set(b["bind"]), set(a["bind"])
                        effects.add(
                            LOOSER
                            if less < more
                            else TIGHTER
                            if more < less
                            else UNCLEAR
                        )
                    done = {"when", "expires", "contract", "bind", "role", "mode"}
                    if ("quorum" in a) != ("quorum" in b):
                        effects.add(TIGHTER if "quorum" in b else LOOSER)
                    elif "quorum" in a:
                        before_n, after_n = int(a["quorum"]), int(b["quorum"])
                        if before_n != after_n:
                            effects.add(TIGHTER if after_n > before_n else LOOSER)
                        if set(a["exclude"]) - set(b["exclude"]):
                            effects.add(LOOSER)
                        if set(b["exclude"]) - set(a["exclude"]):
                            effects.add(TIGHTER)
                    done.update({"name", "quorum", "exclude"})
                    if any(a.get(k) != b.get(k) for k in (a.keys() | b.keys()) - done):
                        effects.add(UNCLEAR)
                effect = effects.pop() if len(effects) == 1 else UNCLEAR
                self.add(now if b else was, effect, *texts)

    def allowed(self, id: str, old: list[Data], new: list[Data]) -> None:
        a = {x["action"]: (i, x) for i, x in enumerate(old, 1)}
        b = {x["action"]: (i, x) for i, x in enumerate(new, 1)}
        for action in sorted(a.keys() | b.keys()):
            i, x = a.get(action, (0, {}))
            j, y = b.get(action, (0, {}))
            rule = f"{id}.allow.{j or i}"
            if not x or not y:
                effect = LOOSER if y else TIGHTER
                self.add(
                    rule,
                    effect,
                    self.old.text(rule) if x else "",
                    self.new.text(rule) if y else "",
                )
                continue
            if x["alias"] != y["alias"]:
                # Only the spelling moved, so compare the rules under one name.
                x = rename(x, x["alias"], y["alias"])
            self.rules(x["require"], y["require"])
            self.rules(x["prefer"], y["prefer"], UNCLEAR)
            self.limits(id, x["budget"], y["budget"], rule)
            self.rest(rule, x, y, {"alias", "require", "prefer", "budget"})

    def rest(self, id: str, old: Data, new: Data, done: set[str]) -> None:
        """Report whatever the rules above don't understand."""
        for key in sorted((old.keys() | new.keys()) - done):
            if old.get(key) != new.get(key):
                self.add(
                    id, UNCLEAR, brief(key, old.get(key)), brief(key, new.get(key))
                )

    def declaration(self, id: str, old: Data, new: Data) -> None:
        if old["kind"] != new["kind"]:
            self.add(id, UNCLEAR, self.old.text(id), self.new.text(id))
            return
        done = set()
        for key in ("require", "confirm"):
            if isinstance(old.get(key), list) and isinstance(new.get(key), list):
                self.rules(old[key], new[key])
                done.add(key)
        if "budget" in old:
            self.limits(id, old["budget"], new["budget"])
            done.add("budget")
        for key, added in (
            ("requires", TIGHTER),
            ("effect", LOOSER),
        ):
            if key in old:
                self.names(id, key, old[key], new[key], added)
                done.add(key)
        if old["kind"] == "action":
            self.approvals(id, old["approval"], new["approval"])
            done.add("approval")
        if old["kind"] == "goal":
            self.allowed(id, old["allow"], new["allow"])
            done.add("allow")
        if old["kind"] == "claim" and old["suppress"] != new["suppress"]:
            x, y = self.old.value(old["suppress"]), self.new.value(new["suppress"])
            if x is not None and y is not None:
                effect = TIGHTER if y > x else LOOSER
                self.add(id, effect, self.old.text(id), self.new.text(id))
                done.add("suppress")
        if old["kind"] == "plan":
            self.undone(id, old, new)
            done |= {"undo", "steps", "approval"}
        if old["kind"] == "fact" and old | dict(fresh=0) == new | dict(fresh=0):
            # Only its age moved. Without one it is good for as long as a rule says.
            x, y = (Decimal(d.get("fresh", "Infinity")) for d in (old, new))
            effect = LOOSER if y > x else TIGHTER
            self.add(id, effect, self.old.text(id), self.new.text(id))
            return
        if old["kind"] in ("function", "const", "decision", "fact", "contract"):
            if old != new:
                self.add(id, UNCLEAR, self.old.text(id), self.new.text(id))
            return
        self.rest(id, old, new, done)

    def settings(self) -> None:
        """Parameters that came out differently, with the rules each has a part in."""
        a, b = self.old, self.new
        moved = {r["rule"]: r["effect"] for r in self.rows}
        for id in sorted(a.parameters.keys() | b.parameters.keys()):
            x, y = a.definition(id), b.definition(id)
            if x == y:
                continue
            was, now = a.parameters.get(id), b.parameters.get(id)
            rules = sorted(
                {
                    r
                    for side in (a, b)
                    for r in side.origins.get(id, {}).get("rules", [])
                }
            )
            # A rule may be about one part of what has a row of its own.
            effects = {
                effect
                for rule in rules
                for row, effect in moved.items()
                if row and (rule == row or rule.startswith(row + "."))
            }
            if was == now:
                effect = WORDING  # Only the text or where the value is set.
            elif was and now and was["bounds"] == now["bounds"] and not rules:
                effect = WORDING
            elif was and now and was["bounds"] == now["bounds"] and len(effects) == 1:
                effect = effects.pop()
            else:
                effect = UNCLEAR
            self.rows.append(dict(rule=id, effect=effect, old=x, new=y, affects=rules))

    def undone(self, id: str, old: Data, new: Data) -> None:
        """A plan's steps, who agrees to it and what undoing it may cost."""
        for part in ("steps", "approval"):
            if old[part] != new[part]:
                self.add(id, UNCLEAR, brief(part, old[part]), brief(part, new[part]))
        a, b = old["undo"], new["undo"]
        if a != b:
            # Without a limit, every undo asks.
            x, y = (s.value(e) if e else Decimal(0) for s, e in self.sides(a, b))
            known = x is not None and y is not None and x != y
            effect = (LOOSER if y > x else TIGHTER) if known else UNCLEAR  # type: ignore[operator]
            rule = f"{id}.undo"
            self.add(rule, effect, self.old.text(rule), self.new.text(rule))

    def workflows(self) -> None:
        """Changes to a standard workflow, clause by clause.

        The program holds only the graph a workflow stands for, so a change to one
        isn't in any declaration. `run` reports a strategy that names another graph.
        """
        for id, d in self.new.decls.items():
            if d["kind"] != "strategy" or self.old.decls.get(id) != d:
                continue
            old, new = (s.semantic["graphs"][d["graph"]] for s in (self.old, self.new))
            if old == new or f"{id}.use" not in self.new.spans:
                continue
            before = len(self.rows)
            for rule in sorted(self.old.spans.keys() | self.new.spans.keys()):
                if not rule.startswith(f"{id}."):
                    continue
                clause = rule.removeprefix(f"{id}.")
                x, y = self.old.text(rule), self.new.text(rule)
                if x == y:
                    continue
                effect = UNCLEAR
                if clause.startswith("limit."):
                    limit = clause.removeprefix("limit.")
                    was, now = (int(g["bounds"][limit]) for g in (old, new))
                    if was == now:
                        continue  # One side only wrote out the usual limit.
                    effect = LOOSER if now > was else TIGHTER
                elif clause != "use":
                    a, b = listed(x), listed(y)
                    # A step that isn't written covers every action.
                    if not (a and b) and a | b <= writes(old) | writes(new):
                        a, b = writes(old), writes(new)
                    if a == b:
                        continue
                    # A run can only write with the actions its graph lists.
                    if a ^ b <= writes(old) | writes(new) and (a < b or b < a):
                        effect = LOOSER if a < b else TIGHTER
                self.add(rule, effect, x, y)
            # A policy's budget lowers these, and has a row of its own.
            if len(self.rows) == before and unbounded(old) != unbounded(new):
                self.add(id, UNCLEAR, self.old.text(id), self.new.text(id))

    def sides(self, a: Any, b: Any) -> list[tuple[Side, Any]]:
        return [(self.old, a), (self.new, b)]

    def wording(self) -> None:
        """Rules that decide the same under another name or with other words."""
        said, now = self.old.messages, self.new.messages
        moved = {id: id for id in self.old.spans.keys() & self.new.spans.keys()}
        for id in self.pairs.values():
            moved.pop(id, None)
        for a, b in sorted((moved | self.pairs).items()):
            renamed = a != b and not (PLACE.search(a) and PLACE.search(b))
            if said.get(a) == now.get(b) and not renamed:
                continue
            if any(r["rule"] == b for r in self.rows):
                continue  # Its text is there already.
            self.add(b, WORDING, self.old.text(a), self.new.text(b))
        before, after = self.old.unasked, self.new.unasked
        for id in sorted(before.keys() | after.keys()):
            if before.get(id) != after.get(id):
                rule = f"{id}.approval.none"
                self.add(rule, WORDING, self.old.text(rule), self.new.text(rule))

    def run(self) -> list[Data]:
        a, b = self.old, self.new
        # What an unused definition says changes nothing until a rule uses it.
        for id in sorted(a.decls.keys() | b.decls.keys()):
            if id not in b.decls or id not in a.decls:
                if (b.decls.get(id) or a.decls[id])["kind"] in ("goal", "action"):
                    effect = LOOSER if id in b.decls else TIGHTER
                else:
                    effect = UNCLEAR
                self.add(id, effect, a.text(id), b.text(id))
            elif a.decls[id] != b.decls[id]:
                self.declaration(id, a.decls[id], b.decls[id])
        self.workflows()
        # The rest of the program is worked out from the rules and the exports.
        self.wording()
        self.settings()
        # A deployment can switch arithmetic behavior without editing any rule.
        for feature in ("strictArithmetic", "restrictions"):
            was = feature in a.semantic.get("features", [])
            now = feature in b.semantic.get("features", [])
            if was != now:
                self.add(
                    f"profile.{feature}",
                    TIGHTER if now else LOOSER,
                    "enabled" if was else "disabled",
                    "enabled" if now else "disabled",
                )
        derived = {"decls", "features", "graphs", "packages"}
        derived.add("parameters")
        self.rest("", a.semantic, b.semantic, derived)
        for part in sorted(a.exports.keys() | b.exports.keys()):
            x, y = a.exports.get(part), b.exports.get(part)
            if isinstance(x, dict) and isinstance(y, dict):
                for name in sorted(x.keys() | y.keys()):
                    if x.get(name) != y.get(name):
                        rule = f"exports.{part}.{name}"
                        self.add(
                            rule,
                            UNCLEAR,
                            brief("", x.get(name)),
                            brief("", y.get(name)),
                        )
            elif x != y:
                self.add(f"exports.{part}", UNCLEAR, brief("", x), brief("", y))
        for record in sorted(a.fields.keys() | b.fields.keys()):
            x, y = a.fields.get(record, {}), b.fields.get(record, {})
            for name in sorted(x.keys() | y.keys()):
                if x.get(name) != y.get(name):
                    self.add(
                        f"{record}.{name}",
                        UNCLEAR,
                        brief("", x.get(name)),
                        brief("", y.get(name)),
                    )
        return self.rows


def shown(ty: str, value: Any) -> str:
    """A value the way the policy would write it."""
    if ty == "Duration":
        for unit, size in (("d", 86400000), ("h", 3600000), ("m", 60000), ("s", 1000)):
            if int(value) % size == 0:
                return f"{int(value) // size}{unit}"
        return f"{value}ms"
    if ty == "Bool":
        return str(value).lower()
    return f"${value}" if ty == "USD" else f'"{value}"' if ty == "Text" else str(value)


PLACE = re.compile(r"\.(require|prefer|confirm|approval)\.\d+$")


def approval(action: str, place: int, a: Data) -> str:
    return f"{action}.{a['name']}" if "name" in a else f"{action}.approval.{place}"


def listed(clause: str) -> set[str]:
    """What a workflow's clause lists, as in `act PlaceOrder, CancelOrder`."""
    return {n.strip() for n in clause.partition(" ")[2].split(",") if n.strip()}


def writes(graph: Data) -> set[str]:
    nodes = graph["nodes"].values()
    return {t for n in nodes if n["role"] == "effect" for t in n["tools"]}


def unbounded(graph: Data) -> Data:
    return {k: v for k, v in graph.items() if k != "bounds"}


def unnamed(a: Data) -> Data:
    return {k: v for k, v in a.items() if k != "name"}


def rename(allow: Data, old: str, new: str) -> Data:
    def walk(e: Any) -> Any:
        if not isinstance(e, list):
            return e
        if len(e) == 3 and e[1] == "path" and re.match(rf"{old}(\.|$)", e[2]):
            return [e[0], e[1], new + e[2][len(old) :]]
        return [walk(x) for x in e]

    allow = copy.deepcopy(allow)
    for key in ("require", "prefer"):
        allow[key] = [[id, walk(e)] for id, e in allow[key]]
    return allow


def brief(key: str, value: Any) -> str:
    if value is None:
        return ""
    text = (
        ", ".join(f"{k}: {v}" for k, v in value.items())
        if isinstance(value, dict)
        else str(value)
    )
    text = f"{key} {text}".strip()
    return text if len(text) <= 160 else text[:157] + "..."


def compare(old: Side, new: Side) -> list[Data]:
    return Review(old, new).run()


def render(rows: list[Data]) -> str:
    if not rows:
        return "No rule changed."
    out = []
    for effect in (LOOSER, UNCLEAR, TIGHTER, WORDING):
        found = [r for r in rows if r["effect"] == effect]
        if not found:
            continue
        out.append(f"{effect.capitalize()} ({len(found)})")
        for r in found:
            out.append(f"  {r['rule']}")
            pairs = [[r["old"], r["new"]]]
            if "because" in r:
                out.append(f"      {r['old']}")
                pairs = r["because"]
            for old, new in pairs:
                out += [f"    - {old}"] * bool(old)
                out += [f"    + {new}"] * bool(new)
            if r.get("affects"):
                out.append(f"      affects {', '.join(r['affects'])}")
        out.append("")
    return "\n".join(out).rstrip()
