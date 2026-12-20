"""Scoped operator queries. Correlation keys are opaque operation digests."""

from yodel import Data, digest, compile
from .controller import Host, subject_row
from .policy import compose, identifier, require, sign
from . import store


class Inspector(Host):
    def search(self, token: Data, now: int, **filters: str) -> list[Data]:
        actor = self.identity(token, "inspect", now)
        require(
            set(filters)
            <= set("principal agent objective operation execution correlation".split()),
            "FILTER",
        )
        for value in filters.values():
            identifier(value)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("inspect")
            rows = self.db.execute(
                """SELECT objective,operation,plans.revision,principal,agent
              FROM plans JOIN objectives ON (plans.tenant,objective)=(objectives.tenant,objectives.id)
              WHERE plans.tenant=current_user AND principal=%s AND agent=%s
              AND (%s::text IS NULL OR objective=%s) AND (%s::text IS NULL OR operation=%s)
              ORDER BY objective,plans.revision""",
                (
                    actor["principal"],
                    actor["agent"],
                    filters.get("objective"),
                    filters.get("objective"),
                    filters.get("operation"),
                    filters.get("operation"),
                ),
            )
            found = []
            for row in rows:
                result = dict(
                    row,
                    execution=row["operation"],
                    correlation=digest([self.dep.tenant, row["operation"]]),
                )
                if all(result[k] == v for k, v in filters.items()):
                    found.append(result)
                if len(found) == 50:
                    break
            store.audit(
                self.db,
                self.dep.audit,
                actor,
                "access",
                "SEARCH",
                dict(query=digest(filters), count=len(found)),
                now,
            )
            return found

    def timeline(self, token: Data, op: str, now: int, *, replay: bool = False) -> Data:
        right = "replay" if replay else "inspect"
        actor = self.identity(token, right, now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check(right)
            row = store.one(
                self.db,
                """SELECT p.document,o.phase,o.accounting,o.owner,o.next_review,a.seq,a.principal,a.agent
                FROM operations o JOIN plans p ON (o.tenant,o.id)=(p.tenant,p.operation)
                JOIN objectives a ON (a.tenant,a.id)=(p.tenant,p.objective)
                WHERE o.tenant=current_user AND o.id=%s FOR SHARE OF o""",
                (identifier(op),),
            )
            self.owner(actor, row)
            rows = self.db.execute(
                "SELECT * FROM audit WHERE tenant=current_user AND aggregate=%s ORDER BY seq DESC LIMIT 51",
                (op,),
            ).fetchall()
            require(rows, "AUDIT_GAP")
            seq = rows[0]["seq"]
            previous = ""
            for r in rows:
                require(
                    r["seq"] == seq
                    and sign(
                        self.dep.audit,
                        {k: r[k] for k in ["aggregate", "seq", "previous", "entry"]},
                    )
                    == r["seal"],
                    "AUDIT_INTEGRITY",
                )
                if r != rows[0]:
                    require(previous == r["seal"], "AUDIT_GAP")
                previous = r["previous"]
                seq -= 1
            require(len(rows) == 51 or (seq == 0 and previous == ""), "AUDIT_GAP")
            doc = row["document"]
            item = doc["material"]
            current = subject_row(self.db, doc["subject"])
            engine = item.get("engine")
            rules = []
            if engine:
                spans = compile(item["kind"])["sourceMap"]
                rules = [
                    dict(rule=k, code=v, span=spans.get(k))
                    for k, v in engine["decision"]["reasons"]
                ]
            meters = self.db.execute(
                """SELECT meter,sum(used_delta)::text used,sum(held_delta)::text held FROM entries
                WHERE tenant=current_user AND operation=%s AND owner='tenant' GROUP BY meter""",
                (op,),
            ).fetchall()
            store.audit(
                self.db, self.dep.audit, actor, "access:" + op, right.upper(), {}, now
            )
            return dict(
                profile="Simulation",
                operation=op,
                phase=row["phase"],
                owner=row["owner"] or row["principal"],
                nextWake=row["next_review"],
                unresolved=row["accounting"] in ("HELD", "PARTIAL"),
                approved=dict(
                    version=doc["version"],
                    costs=item["costs"],
                    digest=digest(item["candidate"]),
                ),
                current=dict(
                    version=current["version"],
                    costs=current["item"]["costs"],
                    digest=digest(current["item"]["candidate"]),
                ),
                rules=rules,
                budget=meters,
                events=[
                    dict(sequence=r["seq"], **r["entry"]) for r in reversed(rows[:50])
                ],
            )
