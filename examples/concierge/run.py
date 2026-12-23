"""Carry one task through its workflow. The policy decides, this only does as told."""

from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yodel as y
from yodel import Data
from yodel.flow import Flow
from yodel.journal import explain
from yodel.policy import stamp
from yodel.snapshot import declaration, declarations

from areas import AREAS, TASKS, Area, key, money
from world import TENANT, World

ROOT = Path(__file__).resolve().parent
# Reasons that don't come from a rule with words of its own.
CODES = dict(
    BUDGET_EXHAUSTED="It would go past a limit for this errand.",
    EXPIRED="This request has run out of time.",
    DECLINED="You already said no.",
    APPROVAL_EXPIRED="Your yes has run out.",
    APPROVAL_REQUIRED="You haven't agreed to this.",
    USAGE_UNKNOWN="I can't tell how much has been spent.",
    NO_CANDIDATE="There was nothing to choose from.",
)


class Rules:
    """A policy and what it says to a customer."""

    def __init__(self, area: Area):
        self.area = area
        self.policy = y.load(ROOT / area.policy)
        self.graph: Data = next(iter(self.policy.bundle["semantic"]["graphs"].values()))
        self.facts = declarations(self.policy.bundle, "fact")

    def reasons(self, decision: Data) -> list[str]:
        found = [
            CODES.get(r["code"])
            or r["because"]
            or f"A rule I can't put into words refused it ({r['rule']})."
            for r in self.policy.reasons(decision)
        ]
        return list(dict.fromkeys(found))


class Shared:
    """What every run has in common: claims, unsettled work and who may be asked."""

    def __init__(self, world: World, planner: Any):
        self.world = world
        self.planner = planner
        self.rules = {name: Rules(area) for name, area in AREAS.items()}
        self.claims: dict[str, Data] = {}
        self.unsettled: set[str] = set()

    def refunded(self, booking: str, fee: str) -> None:
        """A proven refund goes back into the budget and frees the claim."""
        self.world.held[booking] = Decimal(fee)
        for claim in [k for k, v in self.claims.items() if v["operation"] == booking]:
            del self.claims[claim]

    def close(self) -> None:
        for rules in self.rules.values():
            rules.policy.close()


class Run:
    """One task. `state` is plain JSON, saved after every step and enough to resume."""

    def __init__(
        self,
        shared: Shared,
        task: Data,
        state: Data | None = None,
        save: Callable[[Data], None] = lambda state: None,
        covers: Callable[[Data], list[Data]] = lambda snapshot: [],
    ):
        self.shared, self.world, self.save = shared, shared.world, save
        # Approvals that an earlier yes gives this proposal, if any.
        self.covers = covers
        self.policy_name, name, self.verb = TASKS[task["kind"]]
        self.rules = shared.rules[self.policy_name]
        self.area, self.policy = self.rules.area, self.rules.policy
        self.tool = name
        self.action = f"{self.policy_name}.{name}"
        if state is None:
            now = self.world.now
            state = dict(
                task=task,
                request=self.area.request(self.world, task),
                started=stamp(now),
                deadline=task.get("deadline")
                or stamp(now + timedelta(days=self.area.days)),
                usage=self.policy.usage(**task.get("usage", {})),
                approvals=task.get("approvals", []),
                skipped=task.get("skip", []),
                looked=None,
                sending=None,
                said="",
                result="OPEN",
            )
        self.state = state
        self.flow = Flow(self.rules.graph, self.policy.digest, state, call=self.ask)
        # Set only between clearing a request and sending it, and never saved.
        self.cleared: str | None = None

    def ask(self, op: str, **fields: Any) -> Data:
        return self.policy.core.send(y.canonical(dict(op=op, **fields)) + b"\n")

    # What the run knows.

    @property
    def subject(self) -> str:
        goal = declaration(self.policy.bundle, "goal")
        id: str = self.state["request"][goal["subject"].split(".")[1]]["id"]
        return id

    @property
    def values(self) -> Data:
        fields = self.flow.journal.fields
        return {f: fields[f]["value"] for f in self.rules.graph["facts"] if f in fields}

    @property
    def choice(self) -> Data:
        options = self.area.options(self.tool, self.state["request"], self.values)
        return self.area.recall(self.flow.journal.fields["choice"]["value"], options)

    def look_up(self) -> Data:
        s = self.state
        s["looked"] = stamp(self.world.now)
        s["usage"] = dict(s["usage"], steps=str(len(s["path"])))
        return self.area.look(self.world, self.tool, s["request"], s["task"])

    def snapshot(self, values: Data, candidates: list[Data], **more: Any) -> Data:
        s, types = self.state, self.policy.exports["records"]["Request"]
        # Each fact is about the one thing in the request that has its key's type.
        about = {ty: s["request"][k] for k, ty in types.items()}
        facts = {}
        for field, fact in self.rules.graph["facts"].items():
            ty = self.rules.facts[f"{self.policy_name}.{fact}"]["input"][1]
            facts[fact] = [
                self.policy.fact(fact, values[field], at=s["looked"], subject=about[ty])
            ]
        clear = f"{self.policy_name}:{self.subject}" not in self.shared.unsettled
        return self.policy.snapshot(
            tenant=TENANT,
            principal=s["task"]["person"],
            request=s["request"],
            candidates=candidates,
            history=dict(clear=clear, verified=False),
            now=self.world.now,
            deadline=s["deadline"],
            trusted=True,
            facts=facts,
            usage=s["usage"],
            approvals=s["approvals"],
            action=self.action,
            **more,
        )

    def judge(self, values: Data, candidate: Data) -> Data:
        return self.policy.evaluate(self.snapshot(values, [candidate]))

    # Moving along the graph.

    def commit(self, tag: str, patch: Data | None = None, **more: Any) -> None:
        self.flow.commit(tag, patch, **more)
        self.save(self.state)

    def advance(self) -> None:
        """Go on until somebody or something else has to answer."""
        while self.flow.role not in (None, "wait"):
            getattr(self, self.flow.node)()
        if self.flow.role is None and self.state["result"] == "OPEN":
            ends = dict(report="DONE", reconcile="UNSETTLED", stop="STOPPED")
            self.state["result"] = ends[self.flow.node]
            self.save(self.state)

    def replans(self) -> bool:
        """Whether the run may start over once more."""
        used = sum(step["tag"] in ("changed", "another") for step in self.state["path"])
        return used < int(self.rules.graph["bounds"]["replans"])

    # One method for each step of the graph.

    def look(self) -> None:
        values = self.look_up()
        action, r = self.tool, self.state["request"]
        if self.area.options(action, r, values):
            return self.commit("found", values)
        self.state["said"] = "I couldn't find anything."
        self.commit("nothing")

    def choose(self) -> None:
        if self.flow.reuse():
            return self.save(self.state)
        s, values = self.state, self.flow.inputs()
        options = self.area.options(self.tool, s["request"], values)
        fresh = [c for c in options if key(c) not in s["skipped"]]
        passing = self.passing(values, fresh)
        if not passing:
            return self.commit("none")
        best = pick = passing[0]
        # A plan has already chosen. Look further only if that is gone.
        chosen = [c for c in passing if c["id"] == s["task"].get("choice")]
        if chosen:
            (pick,) = chosen
        elif self.rules.graph["nodes"]["choose"]["agent"]:
            # The policy's own favourite stands if the reply is no use.
            offers = {c["id"]: self.area.say(self.world, c) for c in passing}
            id = self.shared.planner.pick(s["task"]["wish"], offers)
            pick = next((c for c in passing if c["id"] == id), best)
        self.commit("picked", dict(choice=self.area.keep(pick)))

    def passing(self, values: Data, options: list[Data]) -> list[Data]:
        """The options the rules accept, best first. If none, `said` has the reasons."""
        # `evaluate` names one winner, so ask about each to get the whole list.
        passing, refused = [], Counter[str]()
        for c in options:
            decision = self.judge(values, c)["decision"]
            if decision["verdict"] in ("ALLOW", "NEEDS_APPROVAL"):
                passing.append(c)
            else:
                refused.update(self.rules.reasons(decision))
        why = [f"{t} ({n} of {len(options)})" for t, n in refused.most_common(3)]
        self.state["said"] = "" if passing else " ".join(["Nothing fits.", *why])
        ranked = []
        while passing:
            found = self.policy.evaluate(self.snapshot(values, passing))["selected"]
            ranked.append(found)
            passing.remove(found)
        return ranked

    def review(self) -> None:
        decision = self.judge(self.values, self.choice)["decision"]
        if decision["verdict"] == "ALLOW":
            return self.commit("ready", dict(review=y.digest(decision)))
        if decision["verdict"] == "NEEDS_APPROVAL":
            given = self.covers(self.snapshot(self.values, [self.choice]))
            if given:
                self.state["approvals"] += given
                return self.review()
            return self.commit("ask", dict(review=y.digest(decision)))
        self.state["said"] = " ".join(self.rules.reasons(decision))
        self.commit("refused")

    def approve(self) -> None:
        s = self.state
        found = self.judge(self.values, self.choice)
        terms = found["fingerprint"]
        # An earlier yes to these terms still counts, unless it has run out.
        if found["decision"]["verdict"] == "ALLOW":
            if self.flow.reuse(fingerprint=terms):
                return self.save(s)
        answer = s.pop("answer", None)
        if not answer:
            s["terms"] = terms
            s["usage"]["interruptions"] = str(int(s["usage"]["interruptions"]) + 1)
            return self.commit("pending")
        if answer == "yes":
            role = self.policy.exports["roles"][0]
            s["approvals"].append(self.policy.approval(found, role, at=self.world.now))
            return self.commit("yes", dict(approval=terms), fingerprint=terms)
        if answer == "another" and self.replans():
            s["skipped"] = [*s["skipped"], key(self.choice)]
            return self.commit("another")
        s["said"] = "You said no, so I left it."
        if answer == "another":
            s["said"] = "I've shown you as many as I may for one request."
        self.commit("no")

    def refresh(self) -> None:
        s, seen = self.state, self.look_up()
        if self.flow.journal.changed(seen):
            s["changed"] = explain(self.flow.plan(seen))
            if self.replans():
                return self.commit("changed", seen=seen)
            s["said"] = "It keeps changing, so I stopped."
            return self.commit("blocked", seen=seen)
        found = self.judge(seen, self.choice)
        if found["decision"]["verdict"] == "NEEDS_APPROVAL" and self.replans():
            # The yes ran out while something else was going on. Ask again.
            return self.commit("changed", seen=seen)
        if found["decision"]["verdict"] != "ALLOW":
            s["said"] = " ".join(self.rules.reasons(found["decision"]))
            return self.commit("blocked", seen=seen)
        operation, now = found["operation"], self.world.now
        claims = found["decision"]["claims"]
        for claim in claims:
            held = self.shared.claims.get(claim)
            if held and held["until"] > stamp(now):
                s["said"] = "I already have one of these under way."
                return self.commit("blocked", seen=seen)
        until = now + timedelta(milliseconds=self.suppress())
        for claim in claims:
            self.shared.claims[claim] = dict(operation=operation, until=stamp(until))
        s["sending"] = operation
        self.commit("same", seen=seen)
        self.cleared = operation

    def suppress(self) -> int:
        """How long the action's claim lasts."""
        decls = self.policy.bundle["semantic"]["decls"]
        (claim,) = decls[self.action]["acquire"]
        return int(decls[claim[2]]["suppress"][2])

    def act(self) -> None:
        s, c = self.state, self.choice
        operation, cleared, self.cleared = s["sending"], self.cleared, None
        if "total" in c:
            self.world.held[operation] = Decimal(c["total"])
        if cleared != operation:
            # This run was resumed here, so the request may have gone out already.
            answer = "lost"
        else:
            answer = self.world.send(operation, self.tool, c, s["task"]["person"])
        s["usage"]["writes"] = "1"
        if answer == "refused":
            self.release()
            s["said"] = "The other side turned it down. Nothing was charged."
            return self.commit("refused")
        self.commit(answer, dict(receipt=operation))

    def release(self) -> None:
        """Nothing happened, so give back the money and the claim."""
        operation = self.state["sending"]
        self.world.held.pop(operation, None)
        claims = self.shared.claims
        for claim in [k for k, v in claims.items() if v["operation"] == operation]:
            del claims[claim]

    def trace(self) -> tuple[bool, Data | None, bool]:
        """The provider's answer, and whether the run may still ask again."""
        s = self.state
        s["lookups"] = s.get("lookups", 0) + 1
        final, receipt = self.world.trace(s["sending"])
        most = int(self.rules.graph["bounds"]["verificationReads"])
        return final, receipt, s["lookups"] < most

    def verify(self) -> None:
        s = self.state
        _, receipt, again = self.trace()
        if receipt is None:
            return self.commit("pending") if again else self.unresolved()
        decls = self.policy.bundle["semantic"]["decls"]
        proof = decls[decls[self.action]["confirm"][0][1][2]]
        found = self.policy.verify(
            self.snapshot(
                self.values,
                [self.choice],
                receipt=receipt,
                issuer=proof["issuer"],
                observed=stamp(self.world.now),
            )
            | dict(evidence=[y.digest(receipt)])
        )
        if found["decision"]["verdict"] != "ALLOW":
            charged = receipt.get("charged")
            if charged and charged != self.choice["total"]:
                s["said"] = (
                    f"I was charged {money(charged)}, but you agreed to "
                    f"{money(self.choice['total'])}."
                )
            return self.unresolved()
        s["done"] = self.choice
        self.commit("proven", dict(proof=y.digest(receipt)))

    def recover(self) -> None:
        final, receipt, again = self.trace()
        if receipt is not None:
            self.commit("found")
        elif final:
            self.release()
            self.state["said"] = "The request never arrived. Nothing was charged."
            self.commit("never")
        elif again:
            self.commit("pending")
        else:
            self.unresolved()

    def unresolved(self) -> None:
        """Keep the claim and the money held until a person has sorted it out."""
        self.shared.unsettled.add(f"{self.policy_name}:{self.subject}")
        said = self.state["said"] + " I need a person to settle this."
        self.state["said"] = said.strip()
        self.commit("unresolved")

    # What wakes it up.

    @property
    def waits_for(self) -> str | None:
        """"answer" for the customer, "proof" or "trace" for the provider."""
        if self.flow.role != "wait":
            return None
        before = self.state["path"]
        node = self.rules.graph["entry"]
        for step in before[:-1]:
            node = self.rules.graph["nodes"][node]["edges"][step["tag"]]
        return dict(approve="answer", verify="proof", recover="trace")[node]

    def question(self) -> str:
        return f"{self.verb} this? {self.area.say(self.world, self.choice)}"

    def answer(self, word: str, terms: str) -> None:
        """Take the customer's answer to the question that showed these terms."""
        if self.waits_for != "answer" or terms != self.state["terms"]:
            raise ValueError("That question isn't open any more")
        if word not in ("yes", "no", "another"):
            raise ValueError("Answer yes, no or another")
        if stamp(self.world.now) >= self.state["deadline"]:
            self.state["said"] = CODES["EXPIRED"]
            self.commit("expired", generation=self.state["generation"])
        else:
            self.state["answer"] = word
            self.commit("answer", generation=self.state["generation"])
        self.advance()

    def probe(self) -> None:
        """Ask the provider again. The host calls this when time has passed."""
        if (tag := self.waits_for) in ("proof", "trace"):
            s = self.state
            s["cursor"] = s.get("cursor", 0) + 1
            self.commit(tag, generation=s["generation"], cursor=s["cursor"])
            self.advance()
