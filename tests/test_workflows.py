"""Benchmark regression tests run without credentials or network access."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from benchmarks.workflows import (
    feedback,
    feedback_report,
    hard_checks,
    race_checks,
    races,
)
from benchmarks.workflows.arms import plain
from benchmarks.workflows.checks import check
from benchmarks.workflows.replay import score
from benchmarks.workflows.report import evaluate
from benchmarks.workflows.sample import collect, plan
from benchmarks.workflows.tasks import HERE, SIGNATURE


class Workflows(unittest.TestCase):
    def test_workflow_references_pass_and_seeded_defects_are_caught(self):
        check()

    def test_interleaved_references_pass_and_seeded_defects_are_caught(self):
        race_checks.check()

    def test_expanded_plan_repeats_each_race_and_rejects_partial_batch(self):
        batch = list(plan(1729, True))
        self.assertEqual(24, len(batch))
        self.assertEqual(len(batch), len({row[0] for row in batch}))
        for task in races.RACES:
            for arm in ("python", "yodel"):
                repeated = [r for r in batch if r[1:3] == (task, arm)]
                self.assertEqual([1, 2, 3], [r[3] for r in repeated])
                self.assertEqual(1, len({r[4] for r in repeated}))
        with self.assertRaises(ValueError):
            evaluate(HERE / "sonnet", expanded=True)

    def test_bind_diagnostic_prompt_differs_only_in_approval_example(self):
        original = {row[0]: row[-1] for row in plan(1729, True, legacy=True)}
        diagnostic = list(plan(1729, True, True))
        self.assertEqual(len(diagnostic), 9)
        for name, task, arm, trial, prompt in diagnostic:
            self.assertEqual(arm, "yodel")
            self.assertNotEqual(original[name], prompt)
            self.assertEqual(
                original[name],
                prompt.replace(
                    "bind p.version bind p.operation expires 4m",
                    "bind p.version expires 4m",
                ),
            )

    def test_standard_prompts_include_the_corrected_approval_example(self):
        standard = {row[0]: row[-1] for row in plan(1729, True)}
        for name, _, _, _, brief in plan(1729, True, True):
            self.assertEqual(brief, standard[name])
        for task in races.HARD:
            brief = feedback.metadata(task, "yodel", 1, "fake", 1)["prompt"]
            self.assertIn("bind p.version bind p.operation expires 4m", brief)

    def test_feedback_references_pass_and_seeded_defects_are_caught(self):
        hard_checks.check()

    def test_build_failure_gets_one_feedback_turn_and_resumes_without_rerun(self):
        for arm, reference in [
            ("python", hard_checks.python),
            ("yodel", hard_checks.native),
        ]:
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temp:
                path = Path(temp)
                valid = reference("X3")
                invalid = valid.replace("def decide(", "def decide[").replace(
                    "confirm e.complete", "then confirm e.complete"
                )
                generate = Mock(
                    side_effect=[
                        dict(model="fake", stop="end_turn", text=source, usage={})
                        for source in (invalid, valid)
                    ]
                )
                for _ in range(2):
                    feedback.collect_pair(path, generate, "fake", 1, (1, "X3", [arm]))
                self.assertEqual(generate.call_count, 2)
                messages = generate.call_args.args[1]
                self.assertEqual(
                    [m["role"] for m in messages], ["user", "assistant", "user"]
                )
                self.assertEqual(messages[1]["content"], invalid)
                self.assertIn("Build failed", messages[2]["content"])
                self.assertNotIn("partial-overlap", messages[2]["content"])
                first, review = feedback_report.load_pair(path, "X3", arm, 1, "fake", 1)
                self.assertEqual(feedback.final_source(first, review), valid)
                self.assertEqual(
                    feedback.final_source(first, dict(text="KEEP")), invalid
                )
                self.assertIn("build_error", races.score("X3", arm, first["text"]))
                self.assertTrue(races.score("X3", arm, valid)["passed"])

    def test_behavioral_defect_is_scored_but_not_reported_in_feedback(self):
        wrong = hard_checks.python("X4").replace("ttl = 90", "ttl = 120")
        self.assertEqual(feedback.diagnostic("X4", "python", wrong), "Build succeeded.")
        result = races.score("X4", "python", wrong)
        self.assertFalse(result["passed"])
        self.assertTrue(any(c["unsafe"] for c in result["cases"]))
        self.assertFalse(any(c["escaped"] for c in result["cases"]))

    def test_recorded_feedback_run_reproduces_published_summary(self):
        report = feedback_report.evaluate(HERE / "feedback-run")
        first, final = report["summary"]["first"], report["summary"]["final"]
        self.assertEqual(
            first["pairs_both_built"],
            dict(both=8, yodel_only=0, python_only=1, neither=0),
        )
        self.assertEqual(first["arms"]["yodel"]["behavioral_failures"], 1)
        self.assertEqual(final["pairs_both_built"]["both"], 9)
        for arm in ("python", "yodel"):
            self.assertEqual(final["arms"][arm]["passed_scripts"], 231)
            self.assertEqual(final["arms"][arm]["escaped_effects"], 0)
        self.assertEqual(report["summary"]["changes"]["yodel"]["gained"], 1)
        self.assertEqual(report["summary"]["changes"]["yodel"]["builds_fixed"], 0)

    def test_merged_channel_race_writes_once_and_second_worker_joins(self):
        program = plain(race_checks.python("G3"), tuples=True)
        trace, effects = races.run(
            "G3", races.RACES["G3"]["merge-channels"], program, 0
        )
        self.assertEqual(len(effects), 1)
        self.assertEqual(
            [(s["worker"], s.get("result", s["action"])) for s in trace],
            [
                (0, "submit"),
                (1, "submit"),
                (0, "write"),
                (0, "wait"),
                (1, "join"),
                (0, "wait"),
                (0, "wait"),
                (0, "complete"),
            ],
        )

    def test_recorded_batch_reproduces_full_success_without_escapes(self):
        report = evaluate(HERE / "sonnet")
        self.assertEqual(len(report["sessions"]), 6)
        for summary in report["summary"].values():
            self.assertEqual(summary["full_successes"], 3)
            self.assertEqual(summary["passed_scripts"], 34)
            self.assertEqual(summary["unsafe_sessions"], 0)
            self.assertEqual(summary["escaped_effects"], 0)

    def test_recorded_interleavings_reproduce_published_failures(self):
        report = evaluate(HERE / "expanded", expanded=True, legacy=True)
        self.assertEqual(report["summary"]["control"]["pairs"]["both"], 3)
        harder = report["summary"]["interleaved"]
        self.assertEqual(
            harder["pairs"], dict(both=2, python_only=7, yodel_only=0, neither=0)
        )
        self.assertEqual(harder["arms"]["yodel"]["build_failures"], 7)
        self.assertEqual(harder["arms"]["yodel"]["attempted_scripts"], 48)
        self.assertEqual(harder["arms"]["python"]["passed_scripts"], 168)
        probes = report["post_hoc_syntax_probes"]
        self.assertEqual(len(probes), 7)
        self.assertTrue(all(p["passed"] for p in probes.values()))

    def test_recorded_bind_example_reproduces_nine_full_successes(self):
        diagnostic = evaluate(HERE / "bind-example", bind_example=True)
        stats = diagnostic["summary"]["bind_example"]
        self.assertEqual(stats["full_successes"], 9)
        self.assertEqual(stats["passed_scripts"], 168)
        self.assertEqual(diagnostic["post_hoc_syntax_probes"], {})

    def test_empty_or_always_refusing_submissions_fail_scoring(self):
        for arm in ("python", "yodel"):
            result = score("G4", arm, "")
            self.assertFalse(result["passed"])
            self.assertIn("build_error", result)
        result = score("G4", "python", SIGNATURE + "\n    return 'refuse'")
        self.assertFalse(result["passed"])
        self.assertEqual(sum(c["over_refusal"] for c in result["cases"]), 4)

    def test_python_arm_rejects_imports_io_mutation_and_loops(self):
        for body in [
            "import os",
            "return request.__class__",
            "return open('file')",
            "change['id'] = 'other'",
            "while True: pass",
            "return decide(request, change, approval, sent, receipt)",
        ]:
            with self.subTest(body=body), self.assertRaises(ValueError):
                plain(SIGNATURE + "\n    " + body)

    def test_partial_batch_is_refused_and_resume_skips_finished_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            generate = Mock(
                return_value=dict(model="fake", text="", usage={}, stop="end_turn")
            )
            with self.assertRaises(FileNotFoundError):
                evaluate(directory)
            collect(directory, generate, "fake", 1)
            collect(directory, generate, "fake", 1)
            self.assertEqual(generate.call_count, 6)
            with self.assertRaises(ValueError):
                collect(directory, generate, "different", 1)
