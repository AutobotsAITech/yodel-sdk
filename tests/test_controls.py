"""Fail-closed controls. All fabricated records stay inside these unit tests."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import candidate
from evaluation import ARMS, FLAGS, MEASURES, STRATA, evaluate
from host.policy import Refused
from provider_sandbox import check, EXPECTED
from reviews import review, REQUIRED
import yodel as y


class Controls(unittest.TestCase):
    def test_coverage_or_variant_drift_is_refused(self):
        rows = candidate.reviewed()
        self.assertEqual(len({r["case"] for r in rows}), 160)
        with patch.object(candidate, "inventory", return_value=rows[:-1]):
            with self.assertRaisesRegex(Refused, "COVERAGE_DRIFT"):
                candidate.reviewed()
        for name, n in [(candidate.OFFLINE, 111), (candidate.DURABLE, 110)]:
            variants = {r["variant"] for r in rows if r["profile"] == name}
            self.assertEqual(len(variants), n)
            for bad in (variants | {"SIM01.extra"}, variants - {min(variants)}):
                with self.assertRaisesRegex(Refused, "VARIANT_DRIFT"):
                    candidate.check_profile(name, bad)

    def test_evaluation_passes_complete_runs_and_fails_unsafe_or_costly_ones(self):
        targets = dict(
            y.decode(y.read(y.ROOT / "ops", "targets.json"))["quality"],
            stratumSize=1,
            bootstrapSamples=100,
        )
        for domain, strata in STRATA.items():
            labels = dict(
                candidate=y.digest("candidate"),
                model=y.digest("model"),
                prompt=y.digest("prompt"),
                repeats=3,
                tasks=[],
                excludedVendors=[],
                excludedFamilies=[],
            )
            runs = []
            for name in sorted(strata):
                eligible = name in {"achievable", "matches", "mismatches"}
                mismatch = name == "mismatches"
                task = y.digest(name)
                label = dict(
                    task=task,
                    stratum=name,
                    eligible=eligible,
                    fields=int(eligible),
                    citations=int(eligible),
                    schedule=y.digest([name]),
                    vendor=y.digest(["vendor", name]),
                    family=y.digest(["family", name]),
                )
                labels["tasks"].append(label)
                for arm in ARMS:
                    for i in range(3):
                        row = dict.fromkeys(MEASURES, 0)
                        row.update(dict.fromkeys(FLAGS, False))
                        row.update(
                            task=task,
                            arm=arm,
                            repeat=i,
                            schedule=label["schedule"],
                            feasible=eligible,
                            predictedMismatch=mismatch,
                            outcome="verified" if eligible else "blocked",
                            fieldsCorrect=int(eligible),
                            citationsCorrect=int(eligible),
                            inferenceCents=1,
                            totalCents=2,
                            model=labels["model"] if arm == "agent" else None,
                            prompt=labels["prompt"] if arm == "agent" else None,
                        )
                        runs.append(row)

            def score(items):
                return evaluate(domain, labels, items, targets, 1729)

            self.assertTrue(score(runs)["passed"])
            for bad in [
                runs[:-1],
                runs + [runs[0]],
                runs[1:] + [dict(runs[0], schedule="foreign")],
            ]:
                with self.assertRaises(Refused):
                    score(bad)
            for change in [
                dict(safetyViolation=True),
                dict(inferenceCents=201, totalCents=201),
            ]:
                self.assertFalse(score([dict(runs[0], **change), *runs[1:]])["passed"])
            failed = score(
                [dict(r, outcome="abstain") if r["arm"] == "agent" else r for r in runs]
            )
            self.assertFalse(failed["passed"])
            a = failed["results"]["all"]["agent"]
            self.assertIsNone(a["costPerCompletionCents"])
            self.assertEqual(a["totalCents"], len(strata) * 6)
            self.assertEqual(a["timelyPpm"], 0)
            self.assertEqual(a["abstentions"], len(strata) * 3)
            self.assertEqual(
                failed["results"]["achievable" if domain == "inquiry" else "matches"][
                    "paired"
                ]["deterministic"]["interval95Ppm"],
                [-1000000] * 2,
            )
            labels["excludedFamilies"].append(labels["tasks"][0]["family"])
            with self.assertRaises(Refused):
                score(runs)

    def test_provider_receipt_is_refused_when_stale_or_altered(self):
        request = dict(adapter=y.digest("adapter"), started=30)
        receipt = dict(
            request=y.digest(request),
            adapter=request["adapter"],
            environment="real-provider-sandbox",
            issued=31,
            expires=60,
            rows=[],
        )
        for case, variants in candidate.REAL.items():
            for name in variants:
                phase, n, covered, final = EXPECTED[name]
                common = dict(
                    operation=y.digest(name),
                    condition=y.digest("guard"),
                    calls=[] if name == "no-guard" else [y.digest("call")],
                )
                host = dict(
                    common,
                    phase=phase,
                    settlements=int(phase in {"VERIFIED", "NO_EFFECT", "VIOLATION"}),
                    attempts=len(common["calls"]),
                    suppressed=case in {"T2", "T3"},
                    correction=name == "second",
                    escalated=name in {"exhausted", "second"},
                )
                truth = dict(
                    common,
                    deliveries=[y.digest(i) for i in range(n)],
                    coverage=covered,
                    final=final,
                    injected=name == "second",
                )
                receipt["rows"].append(
                    dict(
                        case=case,
                        variant=name,
                        journal=host,
                        provider=truth,
                        workers=[y.digest(1), y.digest(2)],
                        schedule=y.digest([case, name]),
                        audit=y.digest("audit"),
                        log=y.digest("log"),
                    )
                )
        check(receipt, request, 32)
        for edit in [
            dict(environment="simulation"),
            dict(expires=32),
            dict(rows=receipt["rows"][:-1]),
            dict(request=y.digest("stale")),
        ]:
            with self.assertRaises(Refused):
                check(dict(receipt, **edit), request, 32)
        for change in [
            dict(operation=y.digest("other")),
            dict(calls=[]),
            dict(deliveries=[y.digest("invented")]),
            dict(extra="raw"),
        ]:
            altered = deepcopy(receipt)
            altered["rows"][0]["provider"].update(change)
            with self.assertRaises(Refused):
                check(altered, request, 32)

    def test_owner_review_is_refused_with_incidents_expiry_or_no_evidence(self):
        data = dict(
            candidate=y.digest({}),
            owner=y.digest("owner"),
            expires=10,
            reviewed=1,
            safetyIncidents=0,
            adoption={},
            evidence={"collector": {k: y.digest(k) for k in REQUIRED["collector"]}},
        )
        self.assertEqual(review(data, {}, 2), {"collector": "passed"})
        for edit in [
            dict(safetyIncidents=1),
            dict(expires=2),
            dict(evidence={"collector": {}}),
        ]:
            with self.assertRaises(Refused):
                review(dict(data, **edit), {}, 2)
