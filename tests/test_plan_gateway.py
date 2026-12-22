"""One answer approves every operation of a plan in PostgreSQL, or none of them."""

import unittest

from gateway_cases import LabCase, command
from host.controller import plan_review
from host.policy import Refused
from host.sandbox import credential


class PlanApproval(LabCase):
    def submit(self, *keys):
        steps = []
        for key in keys:
            self.lab.publish(key, roles=["Principal"])
            saved = self.g.submit(self.token, command(key), 0)
            self.assertEqual(saved["roles"], ["Principal"], saved)
            steps.append(
                dict(
                    operation=saved["operation"],
                    expected=saved["sequence"],
                    review=saved["review"],
                )
            )
        return steps

    def answer(self, id, steps, **more):
        person = credential(self.dep, role="Principal", actor="reviewer")
        cmd = dict(id=id, steps=steps, review=plan_review(steps)) | more
        return self.g.approve_plan(person, cmd, 1)

    def enforce(self, step, id):
        cmd = dict(id=id, operation=step["operation"], expected=step["expected"] + 1)
        return self.g.enforce(self.token, cmd, 2)

    def test_one_answer_lets_every_operation_go_ahead(self):
        steps = self.submit("plan-a", "plan-b")
        result = self.answer("yes", steps)
        self.assertEqual([s["phase"] for s in result["steps"]], ["REVIEWED"] * 2)
        self.assertEqual(self.answer("yes", steps), result)
        for i, step in enumerate(steps):
            self.assertEqual(self.enforce(step, f"hold-{i}")["phase"], "RESERVED")

    def test_one_stale_operation_refuses_the_whole_answer(self):
        a, b = self.submit("plan-c", "plan-d")
        found = self.answer("stale", [a, dict(b, expected=b["expected"] + 1)])
        self.assertEqual(found, dict(refused="VERSION_CONFLICT"))
        for i, step in enumerate((a, b)):
            cmd = dict(
                id=f"no-{i}", operation=step["operation"], expected=step["expected"]
            )
            refused = self.g.enforce(self.token, cmd, 2)["refused"]
            self.assertEqual(refused, "APPROVAL_REQUIRED")

    def test_the_answer_is_for_the_plan_that_was_shown(self):
        a, b = self.submit("plan-e", "plan-f")
        for steps, more in [
            ([a, b], dict(review=plan_review([b, a]))),
            ([a, a], {}),
        ]:
            with self.assertRaisesRegex(Refused, "APPROVAL_MISMATCH"):
                self.answer("other", steps, **more)
        with self.assertRaisesRegex(Refused, "COMMAND"):
            self.answer("one", [a])


if __name__ == "__main__":
    unittest.main()
