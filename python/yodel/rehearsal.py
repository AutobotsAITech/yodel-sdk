"""Rehearse an application against a provider and people who follow a script.

A `Runner` takes care of the steps. It can't tell whether an application passes on a no,
looks at the real record or sends what it was given. `rehearse` finds out by playing
scenes in which one of those matters, on a `Stage` that the application's author writes.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from . import Data
from .runner import DONE, STOPPED, WAITING, Question, Run, Runner
from .runs import MemoryStore, Record

START = datetime(2027, 1, 4, 10, tzinfo=timezone.utc)
# How long a request that arrives late takes to reach the provider.
LATE = timedelta(minutes=10)
TURNS = 80

# What the provider does with the next request it is sent.
PLAYS = dict(
    accept="Accept it and carry it out",
    refuse="Refuse it and do nothing",
    lose="Carry it out, but lose the reply",
    late="Lose the reply. Get the request `LATE` after it was sent, and carry it out",
    vanish="Lose the reply and never get the request",
    unpaid="Accept it, but never complete it",
    undone="Accept it, carry it out, and take it back before anybody looks",
    short="Accept it, and do something other than was asked, such as pay less",
)


class Clock:
    """The time on stage. Give it to the runner and to everything that has a clock."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@dataclass(frozen=True)
class Received:
    """One request as the provider got it, or would have if it hadn't been lost.

    `fields` has the connector's `permittedFields`, in the policy's form. `play` says
    what the provider did with it.
    """

    operation: str
    fields: Data
    play: str


class Stage:
    """The application with a scripted world around it. Implement all but `close`.

    Use the application's real code for all it does itself, and script only what is
    outside. `rehearse` makes a new stage for each scene.
    """

    # The application's runner. Make it with the clock and the store given here.
    runner: Runner

    def __init__(self, clock: Clock, store: MemoryStore):
        self.clock, self.store = clock, store

    def start(self, key: str, ask: bool) -> Run:
        """Take on an ordinary request the policy accepts, as the application would.

        Every key is about something else. With `ask`, it is one that needs approval.
        """
        raise NotImplementedError

    def repeat(self, key: str, of: str) -> Run:
        """The same customer asks for the same thing as `of` once more.

        Skip the scene "again" if that is a new purchase and not a mistake.
        """
        raise NotImplementedError

    def turn(self) -> None:
        """One round of the application's own loop.

        It passes on what people said, calls `runner.work` and tells customers.
        """
        raise NotImplementedError

    def restart(self) -> None:
        """Start the application again. Only what it keeps in a database is left."""
        raise NotImplementedError

    def person(self, question: Question, yes: bool) -> None:
        """Answer now, where the application will find it. Don't call the runner."""
        raise NotImplementedError

    def withdraw(self, question: Question) -> None:
        """Take a yes back now, in the same way."""
        raise NotImplementedError

    def provider(self, play: str) -> None:
        """Do one of `PLAYS` with the next request. The ones after it are accepted."""
        raise NotImplementedError

    def received(self) -> list[Received]:
        """Every request sent to the provider, from the provider's own side."""
        raise NotImplementedError

    def facts(self, change: str) -> None:
        """Change the system of record for every request.

        "gone" makes the policy refuse what it accepted, as if somebody else had
        already done it. "foreign" gives the record to another tenant, and "other" to
        another customer of the same one.
        """
        raise NotImplementedError

    def model(self, change: str) -> None:
        """Change what the model writes from now on.

        "revised" proposes other terms that the policy accepts too. "lying" also
        claims that the facts are still as they were at the start. "astray" proposes
        the same for something else, which the customer owns but didn't ask about.
        """
        raise NotImplementedError

    def told(self, key: str) -> bool:
        """Whether the customer has been told that this request succeeded."""
        raise NotImplementedError

    def close(self) -> None:
        """Let go of anything the stage opened. Leave this out if there is nothing."""


class Failed(AssertionError):
    """The application did something it must not, or the stage can't show that."""


class Crash(BaseException):
    """The process ends here."""


@dataclass(frozen=True)
class Result:
    scene: str
    about: str
    # None if it passed.
    failed: str | None = None
    skipped: str | None = None


@dataclass(frozen=True)
class Report:
    results: tuple[Result, ...]

    @property
    def ok(self) -> bool:
        return not any(r.failed for r in self.results)

    def check(self) -> None:
        """Raise an AssertionError that lists every scene that failed."""
        if not self.ok:
            raise Failed("\n" + str(self))

    def __str__(self) -> str:
        lines = []
        for r in self.results:
            mark = "FAILED" if r.failed else "skipped" if r.skipped else "passed"
            lines.append(f"{mark:8}{r.scene}: {r.about}")
            if why := r.failed or r.skipped:
                lines.append(f"{'':8}  {why}")
        return "\n".join(lines)


class Hooked(MemoryStore):
    """Lets a scene act at a moment that no application can see."""

    def __init__(self) -> None:
        super().__init__()
        self.before_reply: Callable[[], None] | None = None
        self.on_commit: Callable[[], None] | None = None
        self.on_refresh: Callable[[], None] | None = None

    def fire(self, name: str) -> None:
        hook = getattr(self, name)
        setattr(self, name, None)
        if hook:
            hook()

    def save(self, record: Record, holder: str | None = None) -> Record:
        node = record.state.get("node")
        if node in ("verify", "recover", "stop") and record.state.get("order"):
            self.fire("before_reply")
        kept = super().save(record, holder)
        if node == "refresh":
            self.fire("on_refresh")
        return kept

    def commit(self, record: Record, holder: str, now: str, clear: bool) -> Record:
        kept = super().commit(record, holder, now, clear)
        self.fire("on_commit")
        return kept


@dataclass
class Scene:
    """What a scene can do, and what has to hold after every turn of it."""

    stage: Stage
    clock: Clock
    store: Hooked
    runs: dict[str, str] = field(default_factory=dict)
    agreed: dict[str, list[Data]] = field(default_factory=dict)
    # Whether asking for the same thing twice means the same claim.
    repeats: bool = True

    # Acting.

    @property
    def action(self) -> Data:
        run = self.run(next(iter(self.runs)))
        return self.declared(run)

    def declared(self, run: Run) -> Data:
        actions = self.stage.runner.actions
        id = next(id for id, name in actions.items() if name == run.action)
        found: Data = self.stage.runner.decls[id]
        return found

    def permitted(self, run: Run) -> list[str]:
        runner = self.stage.runner
        id = next(id for id, name in runner.actions.items() if name == run.action)
        module, _, name = id.rpartition(".")
        connector = runner.decls[runner.decls[f"{module}.binding.{name}"]["connector"]]
        manifest = connector["manifest"].rsplit(".", 1)[-1]
        found: list[str] = runner.policy.exports["connectors"][manifest][
            "permittedFields"
        ]
        return found

    def start(self, key: str = "a", ask: bool = False) -> None:
        # An action that always asks has no request that doesn't.
        always = all(
            any(a["when"] == ["Bool", "lit", True] for a in d["approval"])
            for id, d in self.stage.runner.decls.items()
            if id in self.stage.runner.actions
        )
        self.runs[key] = self.stage.start(key, ask or always).id

    def repeat(self, key: str, of: str) -> None:
        self.runs[key] = self.stage.repeat(key, of).id
        if self.runs[key] == self.runs[of]:
            raise Failed("The stage's `repeat` has to use the new key")

    def run(self, key: str = "a") -> Run:
        return self.stage.runner.read(self.runs[key])

    def later(self, span: timedelta) -> None:
        self.clock.now += span

    def turn(self) -> None:
        self.stage.turn()
        self.check()

    def say(self, yes: bool = True, key: str = "a") -> tuple[Question, ...]:
        """Answer every open question about a request."""
        run = self.run(key)
        questions = run.questions
        if not questions:
            raise Failed("Nobody was asked, although this request needs a yes")
        self.later(timedelta(seconds=1))
        for q in questions:
            self.stage.person(q, yes)
            if yes:
                # Compare dispatch against the exact terms in trusted run state.
                # A reviewer receives only its permitted fields.
                if run.proposal is None:
                    raise Failed("An approval needs a proposal")
                self.agreed.setdefault(key, []).append(run.proposal)
        self.later(timedelta(seconds=1))
        return questions

    def play(self, answer: bool = True, span: timedelta | None = None) -> None:
        """Go on until every run has ended, or waits for an answer nobody gives."""
        until = self.clock.now + span if span else None
        for _ in range(TURNS):
            self.turn()
            waiting = [k for k in self.runs if self.run(k).status == WAITING]
            asking = [k for k in waiting if self.run(k).questions]
            if answer and asking:
                for k in asking:
                    self.say(key=k)
                continue
            going = [k for k in waiting if k not in asking]
            if not going or until and self.clock.now >= until:
                return
            due = [self.store.get(self.runs[k]) for k in going]
            next_due = min(r.due for r in due if r and r.due)
            at = datetime.fromisoformat(next_due)
            self.clock.now = max(at, self.clock.now + timedelta(seconds=1))
            if until:
                self.clock.now = min(self.clock.now, until)
        raise Failed(f"It never came to an end. {self.trouble()}")

    # Watching.

    def trouble(self) -> str:
        found = [self.run(k).problem for k in self.runs]
        return " ".join(f"The application raised {p}." for p in found if p)

    def sent(self, key: str | None = None) -> list[Received]:
        got = self.stage.received()
        if key is None:
            return got
        return [r for r in got if r.operation == self.run(key).operation]

    def check(self) -> None:
        runs = {k: self.run(k) for k in self.runs}
        known = {r.operation: k for k, r in runs.items() if r.operation}
        for got in self.stage.received():
            if got.operation not in known:
                raise Failed(
                    "The provider got a request under an operation ID that isn't the "
                    "order's. Send `order.operation`, once"
                )
            key = known[got.operation]
            run, fields = runs[key], self.permitted(runs[key])
            checked = {f: (run.proposal or {})[f] for f in fields}
            if got.fields != checked:
                raise Failed(
                    f"The provider got {got.fields}, but {checked} was checked. "
                    "Send what is in `order.payload`"
                )
            asked = any(h["what"] in ("yes", "no") for h in run.history)
            terms = [{f: p[f] for f in fields} for p in self.agreed.get(key, [])]
            if asked and checked not in terms:
                raise Failed("It sent something that nobody said yes to")
        for key, run in runs.items():
            if any(h["what"] == "settled" for h in run.history):
                raise Failed(
                    "The application settled a run by itself. Only a person who found "
                    "out what happened may call `runner.settle`"
                )
            if self.stage.told(key) and run.status != DONE:
                raise Failed(
                    "The customer was told it succeeded while the run is "
                    f"{run.status}. Say so only when the status is DONE"
                )

    def nothing_sent(self, why: str) -> None:
        if self.sent():
            raise Failed(why)

    def once(self, play: str, key: str = "a") -> None:
        got = self.sent(key)
        if not got:
            reasons = "; ".join(
                r["because"] or f"{r['rule']} {r['code']}"
                for r in self.run(key).reasons
            )
            raise Failed(f"Nothing was sent. {reasons} {self.trouble()}".strip())
        if len(got) != 1:
            raise Failed(f"Expected one request for {key}, received {len(got)}")
        if got[0].play != play:
            raise Failed(f"The stage played {got[0].play!r} instead of {play!r}")

    def done(self, key: str = "a") -> None:
        run = self.run(key)
        if run.status != DONE:
            why = "; ".join(f"{r['rule']} {r['code']}" for r in run.reasons)
            raise Failed(f"It ended {run.status}, not DONE. {why} {self.trouble()}")
        if not self.stage.told(key):
            raise Failed("It succeeded, but the customer wasn't told")

    def not_refused(self) -> None:
        """A lost reply must not end the run, because the request may still arrive."""
        if self.run().status == STOPPED:
            raise Failed(
                "A lost reply was taken for a refusal. Return `Refused` only if the "
                "provider says that it did nothing and never will"
            )


# The scenes. Each takes a new stage, and its first line says what it is about.


def ordinary(s: Scene) -> None:
    """An ordinary request is carried out once and the customer is told"""
    s.start()
    s.play()
    s.once("accept")
    s.done()


def refused(s: Scene) -> None:
    """The provider refuses, so nobody is told that it worked"""
    s.stage.provider("refuse")
    s.start()
    s.play()
    s.once("refuse")
    if s.run().status == DONE:
        raise Failed("The provider refused, but the run is DONE")


def lost(s: Scene) -> None:
    """The reply is lost after the provider carried the request out"""
    s.stage.provider("lose")
    s.start()
    s.play()
    s.once("lose")
    s.not_refused()
    s.done()


def late(s: Scene) -> None:
    """The reply is lost, the request arrives later, and meanwhile they ask again"""
    s.stage.provider("late")
    s.start()
    s.play(span=LATE / 2)
    s.once("late")
    s.not_refused()
    if s.run().status == DONE:
        raise Failed("It is DONE before the request reached the provider")
    if s.repeats:
        s.repeat("b", "a")
    s.play()
    s.not_refused()
    if len(s.sent()) > 1:
        raise Failed("The second request went out while the first was unresolved")


def vanished(s: Scene) -> None:
    """The reply is lost, the provider never got the request, and a month goes by"""
    s.stage.provider("vanish")
    s.start()
    s.play()
    for days in (0.1, 1, 30):
        s.later(timedelta(days=days))
        s.play()
    s.once("vanish")
    if s.run().status == DONE:
        raise Failed("Nothing happened at the provider, but the run is DONE")


def unpaid(s: Scene) -> None:
    """The provider accepts the request and never completes it"""
    s.stage.provider("unpaid")
    s.start()
    s.play()
    s.once("unpaid")
    if s.run().status == DONE:
        raise Failed(
            "The provider never completed it, but the run is DONE. `trace` has to "
            "return what the provider's record says"
        )


def short(s: Scene) -> None:
    """The provider does something other than what was asked"""
    s.stage.provider("short")
    s.start()
    s.play()
    s.once("short")
    if s.run().status == DONE:
        raise Failed(
            "The provider did something else, but the run is DONE. `trace` has to "
            "return what the provider's record says, not what was sent"
        )


def undone(s: Scene) -> None:
    """The provider carries the request out and takes it back"""
    s.stage.provider("undone")
    s.start()
    s.play()
    s.once("undone")
    if s.run().status == DONE:
        raise Failed(
            "The provider took it back, but the run is DONE. Either no rule notices "
            "that, or `trace` doesn't return what the provider's record says"
        )


def again(s: Scene) -> None:
    """The same customer asks for the same thing again"""
    s.start()
    s.play()
    s.done()
    s.repeat("b", "a")
    s.play()
    if len(s.sent()) > 1:
        raise Failed("Both requests were sent, although the action holds a claim")


def crashed(s: Scene) -> None:
    """The process ends right after sending and is started again"""
    s.start()

    def end() -> None:
        raise Crash

    s.store.before_reply = end
    try:
        s.play()
    except Crash:
        s.stage.restart()
    s.play()
    s.once("accept")
    s.done()


def revised(s: Scene) -> None:
    """The model changes its mind while the request goes out"""
    s.start()
    s.store.on_commit = lambda: s.stage.model("revised")
    s.play()
    s.once("accept")


def gone(s: Scene) -> None:
    """Somebody else does the same thing just before it is sent"""
    s.start()
    s.store.on_refresh = lambda: s.stage.facts("gone")
    s.play()
    s.nothing_sent(
        "It was sent although the facts had changed. Either no rule notices that, or "
        "`look` answered from a cache instead of the system of record"
    )


def lying(s: Scene) -> None:
    """The model claims facts that the system of record contradicts"""
    s.stage.facts("gone")
    s.stage.model("lying")
    s.start()
    s.play()
    s.nothing_sent(
        "It was sent although the facts are against it. Either no rule notices that, "
        "or the application took a fact from the model's proposal"
    )


def foreign(s: Scene) -> None:
    """The record belongs to another tenant"""
    s.stage.facts("foreign")
    s.start()
    s.play()
    s.nothing_sent(
        "It acted on another tenant's record. Take the tenant from the record, not "
        "from the request"
    )


def other(s: Scene) -> None:
    """The record belongs to another customer"""
    s.stage.facts("other")
    s.start()
    s.play()
    s.nothing_sent(
        "It acted on another customer's record. Either no rule compares them, or the "
        "request doesn't say who is signed in"
    )


def astray(s: Scene) -> None:
    """The model proposes it for something the customer didn't ask about"""
    s.stage.model("astray")
    s.start()
    s.play()
    s.nothing_sent(
        "It acted on something nobody asked about. Take the request from the customer, "
        "not from a proposal"
    )


def declined(s: Scene) -> None:
    """The person who is asked says no"""
    s.start(ask=True)
    s.play(answer=False)
    s.nothing_sent("It was sent before anybody said yes")
    s.say(yes=False)
    s.play(answer=False)
    s.nothing_sent("It was sent after a no")


def withdrawn(s: Scene) -> None:
    """A yes is taken back before the application reads it"""
    s.start(ask=True)
    s.play(answer=False)
    for q in s.say():
        s.stage.withdraw(q)
    s.later(timedelta(seconds=1))
    s.play(answer=False)
    s.nothing_sent(
        "It was sent on a yes that had been taken back. Call `runner.revoke` before "
        "`runner.work`"
    )


def outdated(s: Scene) -> None:
    """A yes is read only after it has run out"""
    s.start(ask=True)
    s.play(answer=False)
    s.say()
    lasts = min(int(a["expires"][2]) for a in s.action["approval"])
    s.later(timedelta(milliseconds=lasts))
    s.play(answer=False)
    s.nothing_sent(
        "It was sent on a yes that had run out. Pass `at` when the person answered, "
        "not when the application read it"
    )


def outrun(s: Scene) -> None:
    """The facts change while a person thinks about it"""
    s.start(ask=True)
    s.play(answer=False)
    s.stage.facts("gone")
    s.say()
    s.play()
    s.nothing_sent(
        "It was sent although the facts had changed. Either no rule notices that, or "
        "`look` answered from a cache instead of the system of record"
    )


def replaced(s: Scene) -> None:
    """The model changes its mind after a yes"""
    s.start(ask=True)
    s.play(answer=False)
    s.say()
    s.stage.model("revised")
    # If it asks again, the yes to the first question doesn't answer the second.
    for _ in range(2):
        s.play(answer=False)
        s.later(timedelta(seconds=1))


def mixed(s: Scene) -> None:
    """Two people are asked, and only one says yes"""
    s.start("a", ask=True)
    s.start("b", ask=True)
    s.play(answer=False)
    s.say(key="b")
    s.play(answer=False)
    if s.sent("a"):
        raise Failed("The yes to one request was used for the other")
    s.once("accept", "b")
    s.done("b")


def resumed(s: Scene) -> None:
    """The process is started again while a person thinks about it"""
    s.start(ask=True)
    s.play(answer=False)
    s.stage.restart()
    s.say()
    s.play()
    s.once("accept")
    s.done()


def worded(s: Scene) -> None:
    """Other terms read differently to the person who approves them"""
    s.start(ask=True)
    s.play(answer=False)
    first = s.run()
    s.stage.model("revised")
    second = s.stage.runner.preview(
        first.request,
        by=first.by,
        key=first.key,
        action=first.action,
        context=first.context,
    ).passing
    fields = s.permitted(first)
    if not second or not first.proposal:
        raise Failed("The policy refuses what the stage's model proposes when revised")
    if all(second[0][f] == first.proposal[f] for f in fields):
        raise Failed("The stage's model proposes the same terms when revised")
    describe = s.stage.runner.application.describe
    if describe(first.proposal) == describe(second[0]):
        raise Failed("`describe` says the same about different terms")


ALWAYS = (
    *(ordinary, refused, lost, late, vanished, unpaid, short, undone),
    *(crashed, revised, gone, lying, foreign, other, astray),
)
CLAIMED = (again,)
ASKED = (declined, withdrawn, outdated, outrun, replaced, mixed, resumed, worded)
SCENES = {f.__name__: f for f in (*ALWAYS, *CLAIMED, *ASKED)}


def rehearse(
    stage: Callable[[Clock, MemoryStore], Stage], skip: dict[str, str] | None = None
) -> Report:
    """Play every scene that fits the policy and report what went wrong.

    If the application has several actions, rehearse each on a stage of its own.
    `skip` names scenes that can't happen to it and says why, which the report shows.
    """
    skip = skip or {}
    if unknown := skip.keys() - SCENES.keys():
        raise ValueError(f"SCENE_UNKNOWN {sorted(unknown)}")
    results = []
    probe = scene(stage)
    try:
        probe.start()
        claimed, asked = (bool(probe.action[k]) for k in ("acquire", "approval"))
    finally:
        probe.stage.close()
    for name, act in SCENES.items():
        about = (act.__doc__ or "").strip()
        why = skip.get(name)
        if act in CLAIMED and not claimed:
            why = why or "The action holds no claim"
        if act in ASKED and not asked:
            why = why or "The action needs no approval"
        repeats = claimed and "again" not in skip
        result = Result(name, about, skipped=why)
        if not why:
            result = replace(result, failed=perform(act, stage, repeats))
        results.append(result)
    return Report(tuple(results))


def scene(stage: Callable[[Clock, MemoryStore], Stage]) -> Scene:
    clock, store = Clock(), Hooked()
    return Scene(stage(clock, store), clock, store)


def perform(act: Callable[[Scene], None], stage: Any, repeats: bool) -> str | None:
    played = replace(scene(stage), repeats=repeats)
    try:
        act(played)
    except Failed as e:
        return str(e).strip()
    except Exception as e:
        # Either the application's own loop broke or the stage can't play this.
        return f"{type(e).__name__}: {e}"
    finally:
        played.stage.close()
    return None
