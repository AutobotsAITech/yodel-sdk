"""The purchase example that takes a price from either of two catalogs."""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yodel as y
from yodel import cases

EXAMPLE = y.ROOT / "examples/purchase-sources"
SOURCE = (EXAMPLE / "module.yodel").read_text()
BASE = json.loads((EXAMPLE / "cases.json").read_text())["base"]
GROUP = SOURCE[SOURCE.index("requirement ") : SOURCE.index("// Stops a second")]
FIRST = "need Current(p.intent) fresh QuoteLifetime"
SECOND = "need Backup(p.intent) fresh 5m"


TERMS = """contract Terms version 1 for p: Offer {
    p.id p.intent p.item p.quantity p.total p.delivery
}

"""


def change(text, *edits):
    for old, new in edits:
        assert old in text, old
        text = text.replace(old, new, 1)
    return text


def contract(text=SOURCE):
    """The same policy, with a yes that covers named terms and not the whole program."""
    return change(
        text,
        ("bind all", "bind contract Terms"),
        ("action Place", TERMS + "action Place"),
    )


def build(source=SOURCE, **parameters):
    more = dict(parameters=parameters) if parameters else {}
    exports, lock = y.closure(EXAMPLE)
    return y.call(
        "compile",
        module="purchase",
        source=source,
        file="module.yodel",
        exports=exports,
        lock=lock,
        **more,
    )


class Case(unittest.TestCase):
    def policy(self, source=SOURCE, **parameters):
        exports, _ = y.closure(EXAMPLE)
        policy = y.Policy(build(source, **parameters), exports)
        self.addCleanup(policy.close)
        return policy

    def refused(self, code, source=SOURCE, **parameters):
        with self.assertRaisesRegex(ValueError, code) as caught:
            build(source, **parameters)
        return str(caught.exception)

    def snapshot(self, policy, change=(), **more):
        """The example's situation. A key such as `candidates.0.total` can't be a name."""
        base = copy.deepcopy(BASE) | more
        paths = [(path.split("."), value) for path, value in dict(change).items()]
        return cases.prepare(policy, base, paths)

    def verdict(self, policy, change=(), **more):
        snapshot = self.snapshot(policy, change, **more)
        return policy.evaluate(snapshot)["decision"]["verdict"]

    def project(self, *edits, toml="", example=EXAMPLE):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve() / "orders"
        shutil.copytree(example, root)
        path = root / "module.yodel"
        path.write_text(change(path.read_text(), *edits))
        with (root / "yodel.toml").open("a") as file:
            file.write(toml)
        return root

    def cli(self, *args, ok=True):
        done = subprocess.run(
            [y.ROOT / "yodel", *map(str, args)], capture_output=True, text=True
        )
        self.assertEqual(done.returncode == 0, ok, done.stderr + done.stdout)
        return done.stdout if ok else done.stderr + done.stdout
