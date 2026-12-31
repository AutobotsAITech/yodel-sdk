"""An independent contract can veto a permitted proposal or proof, never allow one."""

from copy import deepcopy
import unittest

import yodel as y
from yodel.hosted import Endpoint
from yodel.intent import IntentContract, fingerprint
from yodel.runner import Final, Runner
from tests.test_runner import Desk, REFUNDS, START, ref

ACTION = "refunds.IssueRefund"


def eq(id, left, right):
    return dict(id=id, left=left, op="eq", right={"field": right})


def literal(id, left, op, value):
    return dict(id=id, left=left, op=op, right={"value": value})


def document(*, admission_cap="100", completion_cap="100"):
    return dict(
        version=1,
        actions={
            ACTION: dict(
                admit=[
                    eq("line", "proposal.line", "request.line"),
                    literal("cap", "proposal.amount", "le", admission_cap),
                ],
                complete=[
                    eq("line", "receipt.line", "request.line"),
                    eq("operation", "receipt.operation", "operation"),
                    eq("amount", "receipt.amount", "proposal.amount"),
                    literal("posted", "receipt.posted", "eq", True),
                    literal("cap", "receipt.amount", "le", completion_cap),
                ],
            )
        },
    )


def seal(doc):
    return IntentContract(doc, fingerprint(doc))


class ContractTypes(Desk):
    def test_reviewed_contract_is_immutable_and_action_complete(self):
        doc = document()
        contract = seal(doc)
        doc["actions"][ACTION]["admit"].clear()
        self.assertEqual(
            len(contract.bind(self.policy.bundle, self.policy.exports)._actions), 1
        )
        with self.assertRaisesRegex(ValueError, "INTENT_PIN"):
            IntentContract(doc, contract.pin)
        with self.assertRaisesRegex(ValueError, "INTENT_ACTIONS"):
            seal(dict(version=1, actions={})).bind(
                self.policy.bundle, self.policy.exports
            )

    def test_invalid_paths_types_and_self_disabling_receipt_guard(self):
        for left, right, err in [
            ("proposal.missing", {"value": "x"}, "INTENT_PATH"),
            ("proposal.amount", {"field": "request.customer"}, "INTENT_TYPE"),
            ("proposal.amount", {"value": 100}, "TYPE USD"),
            ("receipt.posted", {"value": True}, "INTENT_PATH"),
        ]:
            with self.subTest(left=left):
                doc = document()
                doc["actions"][ACTION]["admit"][1].update(left=left, right=right)
                with self.assertRaisesRegex(ValueError, err):
                    seal(doc).bind(self.policy.bundle, self.policy.exports)
        doc = document()
        doc["actions"][ACTION]["complete"][2]["when"] = [
            dict(left="receipt.posted", op="eq", right={"value": False})
        ]
        with self.assertRaisesRegex(ValueError, "INTENT_PATH"):
            seal(doc).bind(self.policy.bundle, self.policy.exports)

    def test_missing_unconditional_proof_and_duplicate_ids_fail(self):
        doc = document()
        for rule in doc["actions"][ACTION]["complete"]:
            rule["when"] = [
                dict(left="proposal.payment", op="eq", right={"value": "card"})
            ]
        with self.assertRaisesRegex(ValueError, "INTENT_COMPLETION_EMPTY"):
            seal(doc).bind(self.policy.bundle, self.policy.exports)
        doc = document()
        doc["actions"][ACTION]["admit"].append(
            deepcopy(doc["actions"][ACTION]["admit"][0])
        )
        with self.assertRaisesRegex(ValueError, "INTENT_RULE_ID"):
            seal(doc).bind(self.policy.bundle, self.policy.exports)

    def test_exact_amounts_and_missing_fields_fail_closed(self):
        d = document(admission_cap="100", completion_cap="100")
        checks = seal(d).bind(self.policy.bundle, self.policy.exports)
        req = dict(line=ref("Line", "L1"), customer=ref("Customer", "ana"))
        p = dict(id="a", line=req["line"], amount="99.99", payment="card")

        def admit(proposal):
            return checks.admission(
                ACTION, tenant="acme", request=req, proposal=proposal
            )

        self.assertEqual(admit(p), [])
        self.assertEqual(admit(dict(p, amount="100")), [])
        self.assertEqual(
            admit(dict(p, amount="100.01"))[0]["code"], "INTENT_RULE_FAILED"
        )
        self.assertEqual(admit(dict(p, amount="100.00"))[0]["code"], "INTENT_INPUT")
        missing = dict(p)
        del missing["amount"]
        self.assertEqual(admit(missing)[0]["code"], "INTENT_INPUT")
        self.assertEqual(
            admit(dict(p, line=ref("Line", "L2")))[0]["code"], "INTENT_RULE_FAILED"
        )
        # A list of typed literals works without string-to-number coercion.
        ds = document()
        ds["actions"][ACTION]["admit"].append(
            dict(
                id="amounts",
                left="proposal.amount",
                op="in",
                right={"values": ["90", "99.99"]},
            )
        )
        check = seal(ds).bind(self.policy.bundle, self.policy.exports)
        self.assertEqual(
            check.admission(ACTION, tenant="acme", request=req, proposal=p), []
        )
        self.assertTrue(
            check.admission(
                ACTION, tenant="acme", request=req, proposal=dict(p, amount="100")
            )
        )
        # Test wrong-tenant identity, rejected before evaluation.
        self.assertTrue(admit(dict(p, line=dict(req["line"], tenant="other"))))

    def test_hosted_pin_includes_independent_pin(self):
        endpoint = Endpoint("acme", "shop", "example.invalid", ACTION, "1", True)
        original = endpoint.pin(self.policy)
        check = seal(document())
        self.assertNotEqual(original, endpoint.pin(self.policy, intent=check))
        self.assertNotEqual(
            endpoint.pin(self.policy, intent=check),
            endpoint.pin(self.policy, intent=seal(document(completion_cap="99"))),
        )


class IntentRunner(Desk):
    def use(self, doc=None, policy=None, store=None):
        self.runner = Runner(
            policy or self.policy,
            self.shop,
            store or self.store,
            clock=lambda: self.shop.now,
            intent=seal(doc or document()),
        )
        return self.runner

    def test_independent_admission_filters_before_policy_ranking_and_approval(self):
        self.shop.amount = ["150", "90"]
        self.use()
        run = self.go(self.start())
        self.assertEqual(run.status, "DONE")
        self.assertEqual(len(self.shop.asked), 0)
        self.assertEqual(len(self.shop.sent), 1)
        self.assertEqual(self.shop.sent[0].proposal["amount"], "90")

    def test_independent_admission_cannot_grant_policy_denial(self):
        self.shop.amount = "600"
        self.use(document(admission_cap="1000", completion_cap="1000"))
        run = self.go(self.start())
        self.assertEqual(run.status, "STOPPED")
        self.assertFalse(self.shop.sent)

    def test_proof_veto_of_permitted_accepted_proposal_and_manual_settlement(self):
        self.use(document(admission_cap="200", completion_cap="100"))
        self.shop.amount = "150"
        run = self.go(self.start())
        self.assertEqual(run.waits_for, "answer")
        self.yes(run)
        original = self.shop.trace
        self.shop.trace = lambda op: Final(original(op))
        run = self.go(run)
        self.assertEqual(run.status, "HANDED_OVER")
        self.assertEqual(len(self.shop.sent), 1)
        self.assertIn("INTENT_RULE_FAILED", [r["code"] for r in run.reasons])
        receipt = original(run.operation)
        with self.assertRaisesRegex(ValueError, "NOT_PROVEN"):
            self.runner.settle(run, receipt, by="manager")
        settled = self.runner.settle(run, receipt, by="manager", because="investigated")
        self.assertEqual(settled.status, "SETTLED")  # never success
        self.assertEqual(len(self.shop.sent), 1)

    def test_independent_proof_detects_policy_receipt_mutation(self):
        from yodel.policy import sources

        found = sources(REFUNDS)
        found["source"] = found["source"].replace(
            "    require r.amount == p.amount\n", ""
        )
        with y.Policy(y.call("compile", **found), found["exports"]) as weakened:
            self.shop.receipt = {"amount": "80"}
            no_guard = Runner(
                weakened, self.shop, self.store, clock=lambda: self.shop.now
            )
            self.runner = no_guard
            unsafe = self.go(self.start(key="legacy"))
            self.assertEqual(unsafe.status, "DONE")
            self.store = y.MemoryStore()
            self.use(policy=weakened)
            safe = self.go(self.start(key="guarded"))
            self.assertNotEqual(safe.status, "DONE")
            self.assertIn("INTENT_RULE_FAILED", [r["code"] for r in safe.reasons])
            self.assertEqual(len(self.shop.sent), 2)

    def test_pin_survives_restart_and_missing_or_substituted_contract_cannot_finish(
        self,
    ):
        self.shop.pays = False
        self.use()
        run = self.go(self.start())
        self.assertEqual(run.waits_for, "receipt")
        self.assertEqual(len(self.shop.sent), 1)
        kept = self.store.get(run.id)
        self.assertEqual(kept.state["intentPin"], seal(document()).pin)
        self.shop.now = START.replace(minute=2)
        self.shop.pays = True
        # A worker that forgets the intent cannot claim success.
        self.runner = Runner(
            self.policy, self.shop, self.store, clock=lambda: self.shop.now
        )
        with self.assertLogs(level="ERROR"):
            result = self.go(run)
        self.assertNotEqual(result.status, "DONE")
        self.assertEqual(result.problem, "INTENT_CHANGED")
        self.use(document(completion_cap="99"))
        with self.assertLogs(level="ERROR"):
            result = self.go(run, minutes=1)
        self.assertNotEqual(result.status, "DONE")
        self.assertEqual(result.problem, "INTENT_CHANGED")
        self.use()
        self.assertEqual(self.go(run, minutes=10).status, "DONE")
        self.assertEqual(len(self.shop.sent), 1)
        # Reusing the key through an unconfigured worker cannot strip the pin.
        with self.assertRaisesRegex(ValueError, "KEY_REUSED"):
            self.start(
                runner=Runner(
                    self.policy, self.shop, self.store, clock=lambda: self.shop.now
                )
            )


if __name__ == "__main__":
    unittest.main()
