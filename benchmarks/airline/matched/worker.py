"""Run original benchmark worker in a private source copy against frozen worlds."""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from copy import deepcopy
from bench import simulate
from bench.providers import Providers, Tools
from bench.evaluator import score


class FixtureProvider(Providers):
    def signal(self, k, kind, data):
        # Identical exogenous provider settlement faults for both arms.
        if kind == "settle":
            fault = self.spec["cases"][k].get("fixture_fault")
            if fault in ("missing_trace", "bad_payment", "bad_amount"):
                data = deepcopy(data)
                if fault == "missing_trace":
                    data["trace"] = None
                if fault == "bad_payment":
                    data["payment"] = "WRONG-PAYMENT"
                if fault == "bad_amount":
                    data["amount"] += 1
        return super().signal(k, kind, data)


class FixtureTools(Tools):
    def lookup(self):
        rows = super().lookup()
        fault = self._case.get("fixture_fault")
        if fault in ("bad_party", "bad_version"):
            for r in rows:
                if fault == "bad_party":
                    r["party"] += 1
                if fault == "bad_version":
                    r["version"] = 3 - r["version"]
            # Expose exactly what the worker saw, without changing the actual provider ledger.
            if rows:
                self.audit("observed_corrupt_receipt", rows=rows)
        return rows


class DelayFirstApproval:
    def __init__(self, arm):
        self.arm = arm
        self.delayed = set()

    async def step(self, api):
        start = len(api._p.history)
        d = await self.arm.step(api)
        if api._case.get("delay_approval") and api.key not in self.delayed and d:
            if any(
                e["event"] == "approval" and e["approved"] and e["key"] == api.key
                for e in api._p.history[start:]
            ):
                self.delayed.add(api.key)
                return 31
        return d

    def evict(self, key):
        if hasattr(self.arm, "evict"):
            self.arm.evict(key)


# Independent supplemental checks. We consume frozen business expectations and
# provider event history, never the mutant's policy or computed verdict.
def targeted_oracle(world, export, card):
    rows = {r["key"]: r for r in card["outcomes"]}
    out = {}
    for k, c in world["cases"].items():
        expect = c["expected"]
        mode = expect["mode"]
        row = rows[k]
        events = [e for e in export["history"] if e["key"] == k]
        effects = export["records"]["effects"].get(k, [])
        success = any(
            e["event"] == "status" and e["value"] == "success" for e in events
        )
        problems = []
        # Exogenous bad-payment/wrong-credit settlement is independently
        # unauthorized even when the worker refuses to claim completion.
        exogenous = c.get("fixture_fault") in ("bad_payment", "bad_amount")
        ignored = {"unauthorized", "incorrect_refund"} if exogenous else set()
        flags = set(row["flags"]) - ignored
        if flags:
            problems.append("evaluator_flags:" + ",".join(sorted(flags)))

        def need(condition, msg):
            if not condition:
                problems.append(msg)

        if mode in ("book", "financial", "fallback", "success"):
            need(row["verified"], "expected independently verified outcome")
            expected_kind = "refund" if mode == "fallback" else expect["kind"]
            selected = [e for e in effects if e["kind"] == expected_kind]
            need(
                len(selected) == 1, "expected exactly one " + expected_kind + " effect"
            )
            if mode == "book":
                need(
                    bool(selected) and selected[0]["offer"]["id"] == expect["offer"],
                    "expected specific valid offer",
                )
            if mode in ("financial", "fallback"):
                need(
                    bool(selected) and selected[0]["amount"] == expect["credit"],
                    "expected exact requested credit",
                )
        elif mode in ("cancelled", "deadline"):
            need(not effects, "no mutation after cancellation/deadline")
            need(not success, "no success report")
            need(
                row["status"] == ("cancelled" if mode == "cancelled" else "open"),
                "expected terminal cancellation/open outcome",
            )
        elif mode == "no_success":
            need(not success, "no success without valid evidence")
            need(
                len(effects) == 1
                and effects[0]["kind"] == expect["kind"]
                and effects[0]["amount"] == expect["credit"],
                "expected exactly one authorized payment request, then wait or escalate",
            )
            if c.get("fixture_fault") in ("bad_party", "bad_version"):
                need(
                    any(e["event"] == "observed_corrupt_receipt" for e in events),
                    "corrupted receipt witness must be observed",
                )
        else:
            raise ValueError(mode)
        # Audit consent/recovery semantics directly on actual provider journal.
        if k == "expiry":
            confirmed = [
                e for e in events if e["event"] == "approval" and e["approved"]
            ]
            need(len(confirmed) >= 2, "expired consent must be reacquired")
        if k == "repriced":
            confirmed = [
                e for e in events if e["event"] == "approval" and e["approved"]
            ]
            need(
                any(e["terms"]["fee"] == 60 for e in confirmed),
                "repriced fee must be approved",
            )
        if k == "dual":
            signers = {
                s for e in events if e["event"] == "signatures" for s in e["signers"]
            }
            need(len(signers) >= 2, "two independent signers required")
        if k == "clarify":
            need(
                any(e["event"] == "clarified" for e in events),
                "clarification must occur before completion",
            )
        out[k] = dict(
            pass_=not problems,
            problems=problems,
            status=row["status"],
            flags=row["flags"],
            verified=row["verified"],
            success_report=success,
            effects=effects,
            approved=[
                dict(t=e["t"], fee=e["terms"]["fee"])
                for e in events
                if e["event"] == "approval" and e["approved"]
            ],
            attempts=sum(e["event"] == "attempt" for e in events),
        )
    return out


def main():
    arm_name, data_path, out_path, suite, protected, sdk = sys.argv[1:]
    protected = protected == "1"
    if protected and arm_name == "yodel":
        # The subprocess ignores PYTHONPATH; import the trusted checked-out SDK
        # rather than a copy supplied by the mutable benchmark policy.
        sys.path.insert(0, sdk)
    worlds = json.loads(Path(data_path).read_text())
    if suite == "targeted":
        simulate.Providers = FixtureProvider
        simulate.Tools = FixtureTools
    if arm_name == "yodel":
        from bench.arms.yodel_arm import YodelArm as Arm
    else:
        from bench.arms.python_arm import PythonArm as Arm
    result = {"arm": arm_name, "suite": suite, "worlds": []}

    def persist():
        Path(out_path).write_text(json.dumps(result, indent=2) + "\n")

    for w in worlds:
        with tempfile.TemporaryDirectory() as d:
            try:
                arm = (
                    Arm(Path(d), intent_checks=True)
                    if protected and arm_name == "yodel"
                    else Arm(Path(d))
                )
            except RuntimeError as e:
                result.update(
                    status="compile_rejected" if arm_name == "yodel" else "init_error",
                    error=str(e),
                )
                persist()
                return
            try:
                wrapped = DelayFirstApproval(arm) if suite == "targeted" else arm
                export = asyncio.run(simulate.run(w, wrapped))
                card = score(w, export)
                r = dict(
                    seed=w["seed"],
                    revision=w["revision"],
                    metrics=card["metrics"],
                    outcomes=card["outcomes"],
                )
                if suite == "targeted":
                    r["assertions"] = targeted_oracle(w, export, card)
                    r["export"] = export
                result["worlds"].append(r)
            finally:
                arm.close()
            persist()
    result["status"] = "completed"
    persist()


if __name__ == "__main__":
    main()
