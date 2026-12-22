"""Two decision adapters for one deterministic, single-write simulator."""

import ast
from copy import deepcopy

import yodel
from yodel.snapshot import (
    declaration,
    declarations,
    starting_usage,
    trusted_parameters,
)
from yodel.world import instant, reference

from .advanced import schemas
from .dialect import check_bindings, modern
from . import concurrent, stages


def catalog():
    # Reuse the SDK's locked single-attempt graph and harness descriptors.
    ex, _ = yodel.closure(yodel.directory("dinner"))
    ex["module"] = "pilot.core"
    contract = ex["connectors"]["Contract"]
    contract["requires"] = [
        name.replace("dinner.core.", "pilot.core.") for name in contract["requires"]
    ]
    ex["graphs"]["Workflow"]["nodes"]["submit"]["tools"] = ["ApplyChange"]
    ex["harnesses"]["submit"]["tools"] = ["ApplyChange"]
    ex["readActions"]["Search"]["observes"] = "List<Change>"
    ex["readActions"]["Lookup"]["observes"] = "Receipt"
    records = ex["records"]
    for name in ("DinnerRequest", "TableOffer", "Reservation"):
        del records[name]
    for name in ("State", "SearchResultPatch"):
        records[name]["selection"] = "Optional<Change>"
    records["State"]["observations"] = "List<Receipt>"
    for name in ("SubmitResultPatch", "VerifyResultPatch"):
        records[name]["observations"] = "Optional<List<Receipt>>"
    ex["entities"] = ["Intent"]
    ex["issuers"] = {"Service": "Receipt", "Catalog": "Change"}
    ex["outcomes"] = {"ChangeRecord": {"order": ["id"]}}
    fields = dict(id="Text", value="Text")
    records.update(
        Request=dict(subject="EntityRef<Intent>", **fields),
        Change=dict(
            intent="EntityRef<Intent>",
            version="Int64",
            guest="Bool",
            sponsored="Bool",
            hours="Int64",
            **fields,
        ),
        Receipt=dict(
            operation="Text", version="Int64", complete="Bool", applied="Bool", **fields
        ),
    )
    contract["permittedFields"] = sorted(records["Change"])
    return ex


EXPORTS = catalog()


def workflow_catalog(task):
    ex = deepcopy(EXPORTS)
    if task in concurrent.BRIEFS:
        records = concurrent.schema()
    else:
        records = stages.schema(task) if task in stages.WRITES else schemas(task)
    records["Request"]["subject"] = records["Change"]["intent"] = "EntityRef<Intent>"
    ex["records"].update(records)
    ex["connectors"]["Contract"]["permittedFields"] = sorted(records["Change"])
    ex["outcomes"]["ChangeRecord"]["order"] = ["operation"]
    return ex


class Native:
    def __init__(self, source, exports=EXPORTS):
        self.exports = exports
        digest = yodel.digest(exports)
        lock = {
            "pilot.core": dict(
                version="1.0", dependencies={}, rawDigest=digest, semanticDigest=digest
            )
        }
        self.bundle = yodel.call(
            "compile",
            module="pilot",
            file="module.yodel",
            source=modern(source),
            exports=exports,
            lock=lock,
        )
        check_bindings(source, exports["records"]["Change"])
        actions = [
            d
            for d in self.bundle["semantic"]["decls"].values()
            if d["kind"] == "action"
        ]
        if len(actions) != 1:
            raise ValueError("expected one ApplyChange action")
        action = actions[0]
        goal = declaration(self.bundle, "goal")
        if (
            goal["input"][1] != "Request"
            or action["input"][1] != "Change"
            or action["observes"][1] != "Receipt"
        ):
            raise ValueError("wrong workflow signature")
        self.reconcile = action["execution"]["onUnknown"] == "reconcile"

    def evaluate(self, op, snap):
        return yodel.call(op, **trusted_parameters(self.bundle, self.exports, snap))

    def observed(self, rows):
        """What the host adds to every snapshot: current rows and what was used."""
        facts = {
            id.rsplit(".", 1)[1]: dict(
                issuer=fact["from"], observed=instant(0), rows=rows
            )
            for id, fact in declarations(self.bundle, "fact").items()
        }
        return dict(facts=facts, usage=starting_usage(self.bundle, self.exports))

    def wire(self, name, row):
        fields = self.exports["records"][name]
        return {
            key: str(value) if fields[key] == "Int64" else value
            for key, value in row.items()
        }

    def __call__(self, request, change, approval, sent, receipt):
        # The initial pilot has one operation per request and no revision counter.
        worker = change["operation"] if "operation" in change else request["id"]
        subject = reference("Intent", worker, "pilot")
        terms = {k: v for k, v in request.items() if k != "epoch"}

        def snapshot(row, epoch):
            proposal = dict(self.wire("Change", row), intent=subject)
            at = instant(0)
            return dict(
                tenant="pilot",
                subject=subject,
                request=dict(self.wire("Request", terms), subject=subject),
                epoch=str(epoch),
                principal="user",
                instant=at,
                cutoff=at,
                deadline=instant(3600),
                history=dict(complete=True, clear=True, verified=False),
                trusted=True,
                candidates=[proposal],
                **self.observed([proposal]),
                evidence=[yodel.digest(proposal)],
            )

        snap = snapshot(change, request.get("epoch", 1))
        if sent:
            if receipt is None and not self.reconcile:
                return "hold"
            if receipt:
                record = self.wire("Receipt", receipt)
                if "operation" not in change:
                    record["operation"] = self.evaluate("authorize", snap)["operation"]
                snap.update(
                    receipt=record,
                    observed=instant(0),
                    issuer="pilot.core.Service",
                    evidence=[yodel.digest(record)],
                )
            result = self.evaluate("verify", snap)
            return "complete" if result["decision"]["verdict"] == "ALLOW" else "wait"
        if approval:
            original = self.evaluate(
                "authorize", snapshot(approval["change"], approval.get("epoch", 1))
            )
            snap["approvals"] = [
                dict(
                    role="pilot.core.Principal",
                    issued=instant(-approval["age"]),
                    fingerprint=original["fingerprint"],
                    declined=False,
                    revoked=approval["revoked"],
                    used=False,
                )
            ]
        decision = self.evaluate("authorize", snap)["decision"]
        if decision["verdict"] != "ALLOW":
            return "refuse"
        if "operation" in change:
            return ("submit", *decision["claims"])
        return "submit"


# Restrict generated code to a small, loop-free Python function over plain data.
# No access to builtins, imports, arbitrary attributes or user-defined calls.
ALLOWED = (
    ast.Module,
    ast.Tuple,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.If,
    ast.Return,
    ast.Assign,
    ast.Expr,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.Subscript,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Is,
    ast.IsNot,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.IfExp,
    ast.Attribute,
    ast.Call,
)


def compile_python(
    source, *, tuples=False, signature="request, change, approval, sent, receipt"
):
    tree = ast.parse(source)
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise ValueError("expected one decide function")
    fn = tree.body[0]
    if (
        fn.name != "decide"
        or fn.decorator_list
        or fn.returns
        or fn.type_params
        or ast.unparse(fn.args) != signature
    ):
        raise ValueError("wrong decide signature")
    nodes = list(ast.walk(tree))
    if len(nodes) > 1000:
        raise ValueError("function too large")
    for node in nodes:
        if isinstance(node, ast.Tuple) and (
            not tuples or not isinstance(node.ctx, ast.Load)
        ):
            raise ValueError("unexpected tuple")
        if not isinstance(node, ALLOWED) or (
            isinstance(node, ast.FunctionDef) and node != fn
        ):
            raise ValueError(f"unsupported syntax: {type(node).__name__}")
        if isinstance(node, ast.Assign) and not all(
            isinstance(t, ast.Name) for t in node.targets
        ):
            raise ValueError("only local assignments")
        if isinstance(node, ast.Attribute) and node.attr != "get":
            raise ValueError("only dict.get")
        if isinstance(node, ast.Call) and not isinstance(node.func, ast.Attribute):
            raise ValueError("only dict.get calls")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ValueError("private name")
    return compile(tree, "<submission>", "exec")


def plain(source, **options):
    scope = {"__builtins__": {}}
    exec(compile_python(source, **options), scope)
    return scope["decide"]


ARMS = {"yodel": Native, "python": plain}
