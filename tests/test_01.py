import copy
import json
import random
import re
import runpy
import tempfile
import unittest
from pathlib import Path

import jsonschema
import yodel as y
from yodel.faults import vectors

NAMES = ("dinner", "shopping", "returns", "inquiry")


def build(ex):
    spec = y.inputs("inquiry")
    spec["exports"] = ex
    spec["lock"]["market.pilot"]["semanticDigest"] = y.digest(ex)
    return y.call("compile", **spec)


class Compiler(unittest.TestCase):
    def test_compiled_bundles_match_ir_schema_and_reject_extra_fields(self):
        schema = y.decode(y.read(y.ROOT / "schemas", "ir-2.0.json"))
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        for name in NAMES:
            bundle = y.compile(name)
            validator.validate(bundle)
            validator.validate(bundle["semantic"])
            self.assertFalse(validator.is_valid(dict(bundle, extra="bad")))
        for case in vectors()["codec"][5:]:
            validator.validate(case["value"])

    def test_L01_codec_vectors_and_inquiry_match_published_digests(self):
        v = vectors()
        for item in v["codec"]:
            self.assertEqual(y.canonical(item["value"]), item["canonicalUtf8"].encode())
            self.assertEqual(y.digest(item["value"]), item["sha256"])
        inquiry = y.compile("inquiry")
        self.assertEqual(inquiry["semantic"], v["program"])
        self.assertEqual(
            inquiry["semanticDigest"],
            "1a963c89fbd8d0ef018a42a16570e148d2693c8275211f5937aec1e53f04f372",
        )
        self.assertEqual(
            inquiry["lockDigest"],
            "78b7bde29677e85257d749a0de74af0205a58ad1d2e4af0765e47bc760834935",
        )

    def test_L01_python_builders_and_source_compile_to_same_semantics(self):
        for name in NAMES:
            pkg = runpy.run_path(str(y.directory(name) / "builder.py"))["package"]
            v = y.compile(name)
            self.assertEqual(pkg.build()["semantic"], v["semantic"])
            self.assertNotEqual(pkg.build()["sourceMap"], v["sourceMap"])
            self.assertEqual(
                y.compile(name, "// é\r\n" + y.inputs(name)["source"])["semantic"],
                v["semantic"],
            )
            self.assertEqual(y.load_bundle(name, y.canonical(v)), v)

    def test_reordered_declarations_keep_the_same_semantic_digest(self):
        parts = re.split(r"\n\n(?=\w)", vectors()["source"])
        for seed in range(100):
            decls = parts[1:]
            random.Random(seed).shuffle(decls)
            data = y.compile("inquiry", "\n\n".join([parts[0], *decls]))
            self.assertEqual(data["semanticDigest"], vectors()["semanticDigest"])

    def test_L02_tampered_bundles_paths_and_locks_are_rejected(self):
        v = y.compile("dinner")
        for key, bad in [
            ("features", ["surprise"]),
            ("minimum", "9.0"),
            ("extra", True),
        ]:
            wire = copy.deepcopy(v)
            wire["semantic"][key] = bad
            wire["semanticDigest"] = y.digest(wire["semantic"])
            with self.assertRaisesRegex(ValueError, "BUNDLE"):
                y.load_bundle("dinner", y.canonical(wire))
        for bad_bytes in (b'{"x":1,"x":2}', b"1.2", b"NaN", b'"\xff"', b'"\\ud800"'):
            with self.assertRaises(ValueError):
                y.decode(bad_bytes)
        with self.assertRaisesRegex(ValueError, "PATH_ESCAPE"):
            y.compile("../dinner")
        spec = y.inputs("inquiry")
        spec["exports"]["version"] = "9"
        with self.assertRaisesRegex(ValueError, "LOCK_MISMATCH"):
            y.call("compile", **spec)

    def test_transitive_lock_closure_rejects_byte_drift_and_import_cycles(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root).resolve()
            a = y.inputs("dinner")["exports"]
            b = y.inputs("returns")["exports"]
            a["dependencies"] = {b["module"]: y.digest(b)}

            def write():
                lock = {}
                for ex, name in [(a, "exports.json"), (b, b["module"] + ".json")]:
                    (base / name).write_bytes(y.canonical(ex))
                    lock[ex["module"]] = dict(
                        version=ex["version"],
                        rawDigest=y.digest(ex),
                        semanticDigest=y.digest(ex),
                        dependencies=ex["dependencies"],
                    )
                (base / "yodel.lock").write_bytes(y.canonical(lock))

            write()
            (base / "sitecustomize.py").write_text("raise SystemExit(1)")
            self.assertEqual(y.closure(base)[0], a)
            (base / (b["module"] + ".json")).write_bytes(y.canonical(b) + b" ")
            with self.assertRaisesRegex(ValueError, "LOCK_MISMATCH"):
                y.closure(base)
            b["dependencies"] = {a["module"]: y.digest(a)}
            write()
            (base / (a["module"] + ".json")).write_bytes(y.canonical(a))
            with self.assertRaisesRegex(ValueError, "IMPORT_CYCLE"):
                y.closure(base)

    def test_L03_A46_invalid_source_reports_specific_diagnostic_code(self):
        for old, new, code in [
            ("eligibleListing", "EligibleListing", "NAME_UNKNOWN"),
            (
                "p.requester == t.requester",
                "p.requester == t.requester == t.requester",
                "SYNTAX_COMPARE",
            ),
            ("confirm oneVerifiedDelivery(history, t)", "", "MISSING_CONFIRM"),
            ("p.requester == t.requester", "now() == t.requester", "NAME_UNKNOWN"),
            ("p.requester == t.requester", "p.vendor == t.requester", "TYPE"),
            ("retries: 2", "retries: -1", "LIMIT"),
            ("retries: 2", "retries: 01", "NUMBER"),
            ("reads: 10", "reads: 10 reads: 11", "DUPLICATE"),
            ("reads: 10", "reads: $10", "TYPE"),
            ("reads: 10", "reads: 10kg", "NUMBER"),
            ("reads: 10", "reads: 9223372036854775808", "INTEGER"),
            ("authority SendVendorInquiry", "authority Root", "NAME_UNKNOWN"),
            ("onUnknown reconcile", "onUnknown stop", "MUTATION"),
            ("30m", "30m /* open", "UNTERMINATED_COMMENT"),
            ("30m", "0s", "DURATION"),
            ("30m", "-1m", "DURATION"),
            ("p.requester == t.requester", "not " * 40 + "true", "NESTING"),
            ("p.requester == t.requester", "true == false == true", "SYNTAX_COMPARE"),
            ("confirm VendorDelivery(p, e)", "confirm true", "PROOF_PATH"),
            (
                "approval Principal {",
                "approval Principal when p.channel == e.status {",
                "NAME_UNKNOWN",
            ),
        ]:
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, code):
                y.compile("inquiry", vectors()["source"].replace(old, new))
        ex = y.inputs("inquiry")["exports"]
        ex["records"]["Inquiry"]["loop"] = "Inquiry"
        with self.assertRaisesRegex(ValueError, "TYPE_CYCLE"):
            build(ex)

    def test_L04_L05_graph_bypasses_and_prompt_overruns_fail_compilation(self):
        for node, key, target, code in [
            ("search", "selected", "contact", "REVIEW_BYPASS"),
            ("search", "selected", "approval", "REQUIRES approval review"),
            ("contact", "sent", "report", "VERIFY_BYPASS"),
            ("review", "verified", "review", "GRAPH_EXPANSION"),
            ("verify", "pending", None, "RESULT_TAG"),
        ]:
            ex = y.inputs("inquiry")["exports"]
            edges = ex["graphs"]["InquiryGraph"]["nodes"][node]["edges"]
            if target:
                edges[key] = target
            else:
                del edges[key]
            with self.assertRaisesRegex(ValueError, code):
                build(ex)
        ex = y.inputs("inquiry")["exports"]
        ex["harnesses"]["wait_for_principal"]["prompts"] = "3"
        with self.assertRaisesRegex(ValueError, "minimum prompts 3 cap 2"):
            build(ex)

    def test_accounting_waits_resume_only_at_their_origin_node(self):
        graph = json.loads(
            y.read(y.ROOT / "fixtures/accounting", "InvoiceReconciliationGraph.json")
        )

        def path(tags, graph=graph):
            return y.call(
                "validatePath",
                graph=graph,
                path=[
                    dict(tag=t, generation=1, cursor=1)
                    | (dict(changed=[]) if t == "draft" else {})
                    for t in tags.split()
                ],
                patch=["packet", "index"],
            )

        self.assertTrue(path("ok extracted vacantMatch ready draft")["admitted"])
        self.assertEqual(path("ambiguous pending answer")["node"], "clarify")
        for tag in ["blocked", "expired", "invalid"]:
            self.assertEqual(path("ambiguous pending " + tag)["node"], "stop")
        for tags in [
            "ambiguous pending decision",
            "ok extracted vacantMatch ready draft ack pending changed",
        ]:
            with self.assertRaisesRegex(ValueError, "WAIT_ORIGIN"):
                path(tags)
        for tag, target in [
            ("answer", "review"),
            ("answer", "stop"),
            ("changed", "match"),
        ]:
            bad = copy.deepcopy(graph)
            bad["nodes"]["wait"]["edges"][tag] = target
            with self.assertRaisesRegex(ValueError, "WAIT_ORIGIN"):
                path("ambiguous pending " + tag, bad)

    def test_L06_dependency_modes_compile_and_untrackable_ones_fail(self):
        for dep, mode in [
            ("p.listing", "continuous"),
            ("p.listing.*", "whole"),
            ("p.terms", "current"),
            ("opaque", None),
        ]:
            ex = y.inputs("inquiry")["exports"]
            ex["functions"]["matchesSelectedOffer"]["dependencies"] = [dep]
            if mode:
                self.assertTrue(
                    any(
                        d["mode"] == mode and d["source"] == dep.rstrip(".*")
                        for d in build(ex)["semantic"]["dependencies"]
                    )
                )
            else:
                with self.assertRaisesRegex(ValueError, "DEP_UNTRACKABLE"):
                    build(ex)
