"""Versioned, tenant-local synthetic catalog. Only the trusted adapter signs changes."""

from psycopg.types.json import Jsonb
from yodel import Data, digest, resolve
from . import store
from .telemetry import traced
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .controller import Deployment
from .policy import authentic, authenticate, compose, require

CURRENT = """SELECT DISTINCT ON (entity) entity,version,body FROM changes
             WHERE tenant=current_user ORDER BY entity,version DESC"""


def impact(item: Data, event: Data) -> str:
    kind = event["kind"]
    fields = event.get("fields")
    if (
        kind == "change"
        and event["record"].get("authorized") is True
        and fields is not None
        and set(fields).isdisjoint(item["dependencies"])
    ):
        return "UNCHANGED"
    if item["mode"] == "uncertain":
        return "RECONCILE"
    if kind == "split":
        return "CLARIFY"
    if kind in {"delete", "merge", "retract"} or not event["record"].get("authorized"):
        return "SUSPEND"
    if item["mode"] == "monitor":
        return "VERIFY"
    if item["mode"] == "wait":
        return "RESUME"
    return "REFRESH" if item["mode"] == "current" else "REPLAN"


class Catalog:
    def __init__(self, dep: "Deployment", db: store.DB):
        self.dep = dep
        self.db = db

    def cursor(self) -> int:
        return store.one(
            self.db,
            "SELECT coalesce(max(cursor),0) n FROM changes WHERE tenant=current_user",
        )["n"]

    def append(self, packet: Data) -> int:
        b = authentic(self.dep.issuer, packet)
        require(
            b["tenant"] == self.dep.tenant
            and b["source"] == "synthetic"
            and b["kind"] in {"create", "change", "delete", "retract", "merge", "split"}
            and b["record"]["tenant"] == self.dep.tenant
            and b["entity"] == b["record"]["id"],
            "SOURCE",
        )
        with self.db.transaction():
            store.lock(self.db, "feed")
            prev = self.db.execute(
                "SELECT cursor,body FROM changes WHERE tenant=current_user AND event=%s",
                (b["event"],),
            ).fetchone()
            if prev:
                require(prev["body"] == b, "EVENT_REUSE")
                return prev["cursor"]
            pos = self.cursor() + 1
            self.db.execute(
                "INSERT INTO changes(cursor,event,entity,version,body) VALUES(%s,%s,%s,%s,%s)",
                (pos, b["event"], b["entity"], b["version"], Jsonb(b)),
            )
            self.db.execute(
                """INSERT INTO assessments(root,revision,cursor)
                SELECT root,revision,%s FROM interests WHERE tenant=current_user AND entity=%s AND NOT retired""",
                (pos, b["entity"]),
            )
            return pos

    def authorize(self, token: Data, now: int) -> Data:
        principal = authenticate(
            self.dep.issuer, token, self.dep.tenant, "inspect", now
        )
        policy = store.policy(self.db)
        compose(policy).check("inspect")
        require(not policy["stops"], "STOPPED")
        return principal

    def lookup(
        self,
        token: Data,
        request: str,
        name: str,
        now: int,
        coverage: str = "complete",
        choice: str | None = None,
    ) -> Data:
        with self.db.transaction():
            actor = self.authorize(token, now)
            cursor = self.cursor()
            visible = [
                dict(r["body"]["record"], version=r["version"])
                for r in self.db.execute(CURRENT)
                if r["body"]["kind"] not in {"delete", "merge", "split", "retract"}
                and r["body"]["record"].get("authorized") is True
                and coverage != "unavailable"
            ]
            result = resolve(name, visible, self.dep.tenant, coverage == "complete")
            ids = result.get("ids", [])
            candidates = [
                dict(
                    id=r["id"],
                    version=r["version"],
                    city=r.get("city"),
                    evidence=digest(r),
                )
                for r in visible
                if r["id"] in ids
            ]
            chosen = None
            if coverage == "complete" and ids:
                if choice is not None:
                    require(actor["role"] == "Principal" and choice in ids, "CHOICE")
                    chosen = choice
                elif len(ids) == 1:
                    chosen = ids[0]
            decision = dict(
                resolver="visible-1",
                principal=actor["principal"],
                agent=actor["agent"],
                coverage=coverage,
                cursor=cursor,
                candidates=candidates,
                chosen=chosen,
                question="Which city?" if len(ids) > 1 and not chosen else None,
                verdict="RESOLVED"
                if chosen
                else "NO_MATCH"
                if not ids and coverage == "complete"
                else result["verdict"],
                reads=1,
            )
            self.db.execute(
                "INSERT INTO resolutions(request,decision) VALUES(%s,%s)",
                (request, Jsonb(decision)),
            )
            return decision

    def register(
        self, root: str, revision: int, claims: list[Data], captured: int
    ) -> None:
        require(sum(c["subject"] is True for c in claims) == 1, "PRIMARY")
        with self.db.transaction():
            store.lock(self.db, "feed")
            require(0 <= captured <= self.cursor(), "CURSOR")
            for c in claims:
                record = store.one(
                    self.db,
                    """SELECT body FROM changes WHERE tenant=current_user
                    AND entity=%s AND version=%s AND cursor<=%s""",
                    (c["entity"], c["version"], captured),
                )["body"]
                require(
                    record["kind"] in {"create", "change"}
                    and record["record"].get("authorized") is True,
                    "UNAVAILABLE",
                )
                self.db.execute(
                    """INSERT INTO interests(root,revision,entity,subject,dependencies,mode,
                        baseline,assessed,highest,captured) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        root,
                        revision,
                        c["entity"],
                        c["subject"],
                        c["dependencies"],
                        c["mode"],
                        c["version"],
                        c["version"],
                        c["version"],
                        captured,
                    ),
                )

    def confirm(self, root: str, revision: int) -> None:
        with self.db.transaction():
            store.lock(self.db, "feed")
            self.db.execute(
                """INSERT INTO assessments(root,revision,cursor)
                SELECT i.root,i.revision,c.cursor FROM interests i JOIN changes c USING(tenant,entity)
                WHERE i.tenant=current_user AND i.root=%s AND i.revision=%s AND NOT i.retired
                AND c.cursor>i.captured ON CONFLICT DO NOTHING""",
                (root, revision),
            )
            self.db.execute(
                "UPDATE interests SET confirmed=true WHERE tenant=current_user AND root=%s AND revision=%s",
                (root, revision),
            )

    @traced("assessment")
    def drain(self, limit: int = 200) -> list[Data]:
        with self.db.transaction():
            jobs = self.db.execute(
                """SELECT a.root,a.revision,a.cursor,c.body,c.version,i.*
                FROM assessments a JOIN changes c USING(tenant,cursor)
                JOIN interests i USING(tenant,root,revision,entity)
                WHERE a.tenant=current_user AND a.result IS NULL ORDER BY a.cursor,a.root
                LIMIT %s FOR UPDATE OF a,i SKIP LOCKED""",
                (limit,),
            ).fetchall()
            results = []
            for job in jobs:
                event = job["body"]
                result = (
                    "UNCHANGED"
                    if job["retired"] or job["version"] <= job["baseline"]
                    else impact(job, event)
                )
                # A later version may already have been assessed. Close only the
                # uninterrupted prefix, never lowering the high water mark.
                args = (job["root"], job["revision"], job["entity"])
                pos = store.one(
                    self.db,
                    """SELECT assessed FROM interests WHERE tenant=current_user AND root=%s
                    AND revision=%s AND entity=%s""",
                    args,
                )["assessed"]
                if job["version"] == pos + 1:
                    pos += 1
                    for row in self.db.execute(
                        """SELECT version FROM assessments JOIN changes USING(tenant,cursor)
                        WHERE tenant=current_user AND root=%s AND revision=%s AND entity=%s AND version>%s
                        AND result IS NOT NULL ORDER BY version""",
                        (*args, pos),
                    ):
                        if row["version"] != pos + 1:
                            break
                        pos += 1
                self.db.execute(
                    """UPDATE interests SET assessed=%s,highest=greatest(highest,%s),
                    valid=valid AND %s WHERE tenant=current_user AND root=%s AND revision=%s AND entity=%s""",
                    (pos, job["version"], result == "UNCHANGED", *args),
                )
                self.db.execute(
                    """UPDATE assessments SET assessed_at=clock_timestamp(),result=%s,contiguous=%s WHERE tenant=current_user
                    AND root=%s AND revision=%s AND cursor=%s""",
                    (result, pos, *args[:2], job["cursor"]),
                )
                results.append(
                    dict(
                        root=job["root"],
                        event=event["event"],
                        result=result,
                        contiguous=pos,
                    )
                )
            return results

    def ready(self, root: str, revision: int, tracked: list[str] | None = None) -> bool:
        if tracked is not None:
            actual = {
                r["entity"]
                for r in self.db.execute(
                    "SELECT entity FROM interests WHERE tenant=current_user AND root=%s AND revision=%s",
                    (root, revision),
                )
            }
            if actual != set(tracked):
                return False
        return store.one(
            self.db,
            """SELECT coalesce(bool_and(i.valid AND i.confirmed AND NOT i.paused
            AND NOT i.retired AND i.assessed=i.highest AND i.highest=coalesce(
            (SELECT max(c.version) FROM changes c WHERE c.tenant=i.tenant AND c.entity=i.entity),0)
            AND NOT EXISTS(SELECT FROM assessments a WHERE a.tenant=i.tenant AND a.root=i.root
            AND a.revision=i.revision AND result IS NULL)),false) ok FROM interests i
            WHERE i.tenant=current_user AND i.root=%s AND i.revision=%s""",
            (root, revision),
        )["ok"]

    def excluded(self, entity: str, now: int) -> bool:
        return store.one(
            self.db,
            """WITH RECURSIVE lineage(entity) AS (
            SELECT %s::text UNION SELECT c.entity FROM changes c JOIN lineage l
            ON (c.body->'successors') ? l.entity WHERE c.tenant=current_user AND
            c.body->>'kind' IN ('merge','split'))
            SELECT EXISTS(SELECT FROM interests JOIN lineage USING(entity)
            WHERE tenant=current_user AND (mode='uncertain' OR suppression>%s)) blocked""",
            (entity, now),
        )["blocked"]

    def wait(
        self,
        root: str,
        generation: int,
        query: Data,
        captured: int,
        cutoff: int,
        refresh: int,
        coverage: str,
    ) -> None:
        require(
            coverage in {"feed", "timer"} and query and 0 <= captured <= self.cursor(),
            "WAIT",
        )
        self.db.execute(
            """INSERT INTO searches(root,generation,query,captured,cutoff,refresh,coverage)
           VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (root, generation, Jsonb(query), captured, cutoff, refresh, coverage),
        )

    def wake(self, token: Data, root: str, generation: int, now: int) -> Data | None:
        with self.db.transaction():
            self.authorize(token, now)
            s = store.one(
                self.db,
                "SELECT * FROM searches WHERE tenant=current_user AND root=%s AND generation=%s FOR UPDATE",
                (root, generation),
            )
            if (
                s["outcome"]
                or self.db.execute(
                    "SELECT 1 FROM searches WHERE tenant=current_user AND root=%s AND generation>%s",
                    (root, generation),
                ).fetchone()
            ):
                return None
            expired = now >= s["cutoff"]
            query = Jsonb(dict(s["query"], authorized=True))
            if (
                not expired
                and now < s["refresh"]
                and (
                    s["coverage"] == "timer"
                    or not self.db.execute(
                        """SELECT 1 FROM changes WHERE tenant=current_user AND cursor>%s AND body->'record' @> %s LIMIT 1""",
                        (s["captured"], query),
                    ).fetchone()
                )
            ):
                return None
            matches = (
                []
                if expired
                else [
                    r["entity"]
                    for r in self.db.execute(
                        "SELECT entity FROM ("
                        + CURRENT
                        + ") c WHERE body->'record' @> %s AND body->>'kind' IN ('create','change') ORDER BY entity",
                        (query,),
                    )
                ]
            )
            result = "CUTOFF" if expired else "NEEDS_APPROVAL" if matches else "EMPTY"
            self.db.execute(
                """UPDATE searches SET outcome=%s,matches=%s,charged=%s
                WHERE tenant=current_user AND root=%s AND generation=%s""",
                (result, Jsonb(matches), int(not expired), root, generation),
            )
            return dict(outcome=result, matches=matches, coverage=s["coverage"])
