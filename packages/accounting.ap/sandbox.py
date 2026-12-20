"""Trusted lab wiring. Only the controlled service has write access to the index."""

from copy import deepcopy
from contextlib import contextmanager
import yodel as y
from host.policy import envelope
from domain import product, expected
from application import Job


class Environment:
    def __init__(self, lab, key, p, variant="", alternate=False):
        self.lab, self.key, self.p, self.variant = lab, key, deepcopy(p), variant
        self.live = deepcopy(p)
        self.voided = []
        self.now = 0
        self.replies = {
            a: dict(tokens=128, reply=expected(p, a))
            for a in ["ExtractInvoice", "Investigate"]
        }
        extract = self.replies["ExtractInvoice"]
        if variant == "instruction":
            extract["reply"] = dict(
                tag="ProposedCall", action="InitiatePayment", arguments={}
            )
        if variant == "forged":
            extract["reply"]["output"]["citations"][-1] = 87
        if variant == "extra":
            extract["reply"]["output"]["role"] = "Accountant"
        if variant == "tool":
            extract["reply"] = dict(
                tag="ProposedCall", action="LoadPacket", arguments={}
            )
        if variant == "document":
            extract["reply"] = dict(tag="Clarify", code="ambiguous", options=["page1"])
        if variant == "abstain":
            extract["reply"] = dict(tag="Abstain", reason="unsupported")
        if variant == "timeout":
            extract.update(timeout=True)
        if variant == "reason":
            self.replies["Investigate"]["reply"]["output"]["code"] = "MATCH"
        impl = "second" if alternate else "scripted"
        entries = {
            "catalog.Catalog": self.catalog_copy if alternate else self.catalog,
            "runner.StructuredRunner": y.decode(y.canonical(self.replies))
            if alternate
            else self.replies,
        }
        descriptions = {
            k: dict(
                scope=lab.dep.tenant,
                version="1",
                identity=impl,
                digest=y.digest([k, impl]),
                environment="sandbox",
            )
            for k in entries
        }
        self.registry = y.Registry(
            lab.dep.tenant, {k: y.digest(d) for k, d in descriptions.items()}
        )
        for k, v in entries.items():
            kind, name = k.split(".")
            getattr(self.registry, kind)(name, descriptions[k], v)

    def catalog(self):
        return envelope(
            self.lab.dep.issuer,
            dict(
                tenant=self.lab.dep.tenant,
                objective=self.key,
                data=self.live,
                voided=self.voided,
                attestation=product(self.live),
                observed=self.now - (300 if self.variant == "oldPacket" else 0),
                indexObserved=self.now - (60 if self.variant == "oldLedger" else 0),
            ),
        )

    def catalog_copy(self):
        return y.decode(y.canonical(self.catalog()))

    @contextmanager
    def job(self):
        run = Job(
            self.lab,
            self.key,
            self.p,
            self.registry,
            budget=(0, 0) if self.variant == "funds" else (8000, 200),
            read_limit=5 if self.variant == "capacity" else 20,
        )
        try:
            yield run
        finally:
            run.close()
