"""Each observation has its own subject, times, version and way to recover."""

import copy
import unittest

import yodel as y
from yodel.facts import explain, refreshes
from test_language import evaluate, offered, shop

NOW = "2027-01-04T19:00:00.000Z"


def codes(result):
    return {code for _, code in result["decision"]["reasons"]}


class Observations(unittest.TestCase):
    def setUp(self):
        self.built = shop()
        self.snap = offered("BUY01")
        self.snap["instant"] = self.snap["cutoff"] = NOW
        self.snap["deadline"] = "2027-02-01T00:00:00.000Z"
        self.row = self.snap["candidates"][0]
        self.snap["candidates"] = [self.row]
        self.issuer = self.snap["facts"]["Current"]["issuer"]
        self.subject = self.row["intent"]

    def seen(self, rows=None, **more):
        rows = [self.row] if rows is None else rows
        return {
            "issuer": self.issuer,
            "observed": "2027-01-04T18:59:00.000Z",
            "rows": rows,
        } | more

    def ask(self, *found):
        snap = dict(self.snap, facts=dict(Current=list(found)))
        return evaluate(self.built, snap)

    def status(self, *found):
        (fact,) = self.ask(*found)["facts"]
        return fact["status"], fact["action"]

    def test_one_object_and_a_list_mean_the_same(self):
        one = dict(self.snap, facts=dict(Current=self.seen()))
        self.assertEqual(evaluate(self.built, one), self.ask(self.seen()))
        self.assertEqual(self.ask(self.seen())["decision"]["verdict"], "ALLOW")

    def test_an_observation_about_another_subject_says_nothing(self):
        other = dict(self.subject, id="Other")
        about = self.seen([dict(self.row, intent=other)], subject=other)
        self.assertEqual(self.status(about), ("MISSING", "REFRESH"))
        both = [about, self.seen(subject=self.subject)]
        self.assertEqual(self.status(*both), ("CURRENT", None))

    def test_each_subject_has_its_own_age(self):
        other = dict(self.subject, id="Other")
        fresh = self.seen([dict(self.row, intent=other)], subject=other)
        old = self.seen(subject=self.subject, observed="2027-01-04T17:00:00.000Z")
        result = self.ask(fresh, old)
        self.assertEqual(codes(result), {"STALE"})
        self.assertEqual(refreshes(result), [("Current", self.subject)])
        self.assertEqual(result["facts"][0]["age"], "7200000")
        self.assertEqual(result["facts"][0]["limit"], "3600000")

    def test_the_issuers_expiry_and_the_policys_age_both_hold(self):
        for until, status in [
            ("2027-01-04T19:00:00.001Z", "CURRENT"),
            (NOW, "STALE"),
        ]:
            with self.subTest(until=until):
                self.assertEqual(self.status(self.seen(validUntil=until))[0], status)
        long = self.seen(
            observed="2027-01-04T17:00:00.000Z", validUntil="2027-02-01T00:00:00.000Z"
        )
        self.assertEqual(self.status(long)[0], "STALE")

    def test_what_was_recorded_after_the_cutoff_is_not_known(self):
        late = self.seen(recorded="2027-01-04T19:00:00.001Z")
        self.assertEqual(self.status(late), ("FUTURE", "REFRESH"))
        self.assertEqual(self.status(self.seen(recorded=NOW))[0], "CURRENT")
        # An earlier answer still stands until the later one is known.
        self.assertEqual(self.status(late, self.seen())[0], "CURRENT")

    def test_the_highest_version_wins_even_over_a_later_look(self):
        changed = dict(self.row, quantity="2")
        lagging = self.seen(version="3", observed=NOW)
        newest = self.seen([changed], version="4")
        self.assertEqual(self.status(lagging, newest), ("NO_ROW", "REPLAN"))
        self.assertEqual(
            self.status(self.seen([changed], version="3"), self.seen(version="4"))[0],
            "CURRENT",
        )

    def test_two_answers_for_one_version_conflict(self):
        changed = [dict(self.row, quantity="2")]
        for a, b in [
            (dict(version="3"), dict(version="3", observed=NOW)),
            ({}, {}),
        ]:
            with self.subTest(a=a):
                pair = self.seen(**a), self.seen(changed, **b)
                self.assertEqual(self.status(*pair), ("CONFLICTED", "INVESTIGATE"))
                self.assertEqual(self.ask(*pair)["decision"]["verdict"], "BLOCKED")
                same = self.seen(**a), self.seen(**b)
                self.assertEqual(self.status(*same)[0], "CURRENT")

    def test_a_look_that_found_nothing_overrides_an_older_row(self):
        gone = self.seen([], subject=self.subject, observed=NOW)
        self.assertEqual(self.status(self.seen(), gone), ("NO_ROW", "REPLAN"))

    def test_the_wrong_issuer_is_told_apart_from_no_answer(self):
        wrong = self.seen(issuer="shopping.core.Sanctions")
        self.assertEqual(self.status(wrong), ("ISSUER", "INVESTIGATE"))
        self.assertEqual(self.status(), ("MISSING", "REFRESH"))
        self.snap["trusted"] = False
        self.assertEqual(self.status(self.seen()), ("UNTRUSTED", "INVESTIGATE"))

    def test_both_boundaries_refuse_a_malformed_observation(self):
        params = y.snapshot.trusted_parameters(
            *self.built, dict(self.snap, facts=dict(Current=[self.seen()]))
        )
        other = dict(self.subject, id="Other")
        for change in [
            dict(expires=NOW),
            dict(validUntil="tomorrow"),
            dict(version="-1"),
            dict(subject=dict(self.subject, tenant="elsewhere")),
            dict(subject=other),  # its row is about something else
        ]:
            bad = copy.deepcopy(params)
            bad["snapshot"]["facts"]["Current"][0].update(change)
            with self.subTest(change=change):
                with self.assertRaisesRegex(ValueError, "FACTS|TYPE"):
                    y.call("evaluate", **bad)

    def test_only_the_stale_fact_needs_a_refresh(self):
        name = "accounting.ap"
        raw = (y.directory(name) / "vectors/AP01.json").read_bytes()
        snap = y.decode(raw)["snapshot"]
        snap["instant"] = snap["cutoff"] = NOW
        snap["facts"]["Packet"]["observed"] = "2027-01-04T18:57:46.000Z"
        snap["facts"]["LedgerState"]["observed"] = "2027-01-04T18:58:47.000Z"
        result = y.evaluate(name, snap)
        self.assertEqual([f for f, _ in refreshes(result)], ["LedgerState"])
        text = explain(result)
        self.assertIn("Age 2m 14s. Valid for 5m.", text)
        self.assertIn("Age 1m 13s. Valid for 1m.", text)
        ledger = text.split("Required action\n")[1]
        self.assertTrue(ledger.strip().startswith("Refresh LedgerState"), text)


if __name__ == "__main__":
    unittest.main()
