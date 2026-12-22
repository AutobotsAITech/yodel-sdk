"""Authenticated, versioned command acceptance. No transport capability in this module."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
import os
import secrets
from psycopg.types.json import Jsonb

from yodel import Data, digest, canonical, decode, directory, evaluate, inputs
from . import store
from .telemetry import traced
from .catalog import Catalog
from .phases import predecessors
from .policy import (
    amount,
    authenticate,
    compose,
    guarantee,
    identifier,
    require,
    sign,
    Refused,
)


@dataclass(frozen=True)
class Deployment:
    url: str
    tenant: str
    issuer: bytes
    review: bytes
    audit: bytes
    contracts: dict[str, Data]
    installed: dict[str, Data]
    # Seconds a settled claim keeps suppressing, from the policy's `suppress`.
    suppress: dict[str, int]


@lru_cache(maxsize=128)
def evaluated(kind: str, snapshot: bytes, package_digest: str) -> Data:
    # Only pure evaluations are reusable. Decisions still require current controls
    # and a fresh approval/claim check for this objective.
    return evaluate(kind, decode(snapshot))


_PACKAGES: dict[str, tuple[tuple, str]] = {}


def stamp(name: str, st: os.stat_result) -> tuple:
    return (name, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def package_state(kind: str) -> tuple:
    # Inode, size, mtime and ctime of the package directory and each entry,
    # without following symlinks. Writes, renames, additions, removals and
    # symlink swaps all change this. User code cannot set ctime.
    base = directory(kind)
    with os.scandir(base) as entries:
        files = sorted(stamp(e.name, e.stat(follow_symlinks=False)) for e in entries)
    return (stamp(".", os.lstat(base)), *files)


def package_digest(kind: str) -> str:
    # Verifying the full lock closure on every submit costs about a third of
    # submit CPU. Reuse a verified digest only while no package file changed.
    state = package_state(kind)
    cached = _PACKAGES.get(kind)
    if cached and cached[0] == state:
        return cached[1]
    value = digest(inputs(kind))
    if package_state(kind) == state:
        _PACKAGES[kind] = (state, value)
    return value


def budget_owner(scope: str, value: str) -> str:
    # Keep readable owners when they fit the 128-character identifier limit.
    # Longer IDs use a "." separator, so a hashed owner never equals a raw one.
    owner = scope + ":" + value
    return owner if len(owner) <= 128 else scope + ".sha256:" + digest(value)


def fingerprint(doc: Data) -> str:
    return digest(["review-v1", doc])


def plan_review(steps: list[Data]) -> str:
    """What one yes to several reviewed operations covers."""
    return digest(["plan-review-v1", [[s["operation"], s["review"]] for s in steps]])


def subject_row(db: store.DB, subject: str) -> Data:
    store.lock(db, "subject:" + subject)
    return store.one(
        db,
        "SELECT item,version FROM catalog WHERE tenant=current_user AND subject=%s ORDER BY version DESC LIMIT 1",
        (subject,),
    )


def plan(db: store.DB, op: str) -> Data:
    return store.one(
        db,
        """SELECT p.objective,p.document,p.review,o.*,a.principal,a.agent,a.seq
        FROM operations o JOIN plans p ON (o.tenant,o.id)=(p.tenant,p.operation)
        JOIN objectives a ON (a.tenant,a.id)=(p.tenant,p.objective)
        WHERE o.tenant=current_user AND o.id=%s FOR UPDATE OF o,a""",
        (op,),
    )


def transition(
    db: store.DB,
    op: str,
    event: str,
    phase: str,
    sender: str,
    accounting: str,
    closure: str,
    identity: Data,
    key: bytes,
    now: int,
) -> Data:
    allowed = predecessors(phase, sender, accounting, closure)
    row = db.execute(
        """UPDATE operations SET phase=%s,sender=%s,accounting=%s,closure=%s
        WHERE tenant=current_user AND id=%s AND phase=ANY(%s) RETURNING phase,sender,accounting,closure,fence""",
        (phase, sender, accounting, closure, op, allowed),
    ).fetchone()
    if row is None:
        raise Refused("STATE_CONFLICT")
    seq = store.one(
        db,
        """UPDATE objectives SET seq=seq+1 WHERE tenant=current_user AND id=(SELECT objective
        FROM plans WHERE tenant=current_user AND operation=%s) RETURNING seq""",
        (op,),
    )["seq"]
    result = dict(row, operation=op, sequence=seq)
    store.audit(db, key, identity, op, event, result, now)
    return result


def admission_generation(db: store.DB, objective: str, item: Data) -> int:
    # Use a separate statement after lock acquisition so a waiter observes the
    # committed stop under READ COMMITTED, even if it began before the operator.
    db.execute("SELECT pg_advisory_xact_lock_shared(713005)")
    row = store.one(
        db,
        """SELECT coalesce(max(generation),0) generation, bool_or(stopped) stopped FROM (
             SELECT DISTINCT ON (tenant,scope,target) generation,stopped
             FROM yodel.admission_controls WHERE (tenant,scope,target) IN (
               ('','global',''),(current_user::text,'tenant',''),
               (current_user::text,'objective',%s),(current_user::text,'provider',%s),
               (current_user::text,'skill',%s),(current_user::text,'withdrawal',%s))
             ORDER BY tenant,scope,target,generation DESC
           ) active""",
        (objective, identifier(item["kind"]), identifier(item["skill"]), item["kind"]),
    )
    require(not row["stopped"], "STOPPED")
    return int(row["generation"])


def check_generation(db: store.DB, doc: Data) -> None:
    require(
        admission_generation(db, doc["objective"], doc["material"])
        == doc.get("admissionGeneration", 0),
        "FENCED",
    )


def valid(
    dep: Deployment, db: store.DB, row: Data, policy: Data, now: int, *, used: bool
) -> None:
    doc = row["document"]
    require(
        sign(dep.review, doc) == row["review"]
        and (dep.tenant, row["id"], row["objective"], row["principal"], row["agent"])
        == (
            doc["tenant"],
            doc["operation"],
            doc["objective"],
            doc["material"]["principal"],
            doc["material"]["agent"],
        ),
        "REVIEW_MISMATCH",
    )
    check_generation(db, doc)
    require(doc["policy"] == digest(policy), "POLICY_CHANGED")
    require(not policy["stops"] and now < policy["leaseUntil"], "STOPPED")
    require(doc["start"] <= now < doc["deadline"], "EXPIRED")
    current = subject_row(db, doc["subject"])
    require(
        current["version"] == doc["version"] and current["item"] == doc["material"],
        "STALE_REVIEW",
    )
    catalog = Catalog(dep, db)
    if doc["material"].get("tracked"):
        store.lock(db, "feed")
        require(
            catalog.ready(
                doc["objective"], doc["revision"], doc["material"]["tracked"]
            ),
            "STALE_DEPENDENCY",
        )
        require(
            not any(catalog.excluded(k, now) for k in doc["material"]["tracked"]),
            "CLAIM_CONFLICT",
        )
    kind = doc["material"]["kind"]
    require(kind in dep.contracts and kind in dep.installed, "UNREGISTERED")
    report = guarantee(
        dep.contracts[kind],
        dep.installed[kind],
        dep.tenant,
        now,
        policy["attestedUntil"],
    )
    require(
        policy["guard"] and report["eligible"] and digest(report) == doc["binding"],
        "GUARANTEE_MISSING",
    )
    approvals = db.execute(
        "SELECT * FROM approvals WHERE tenant=current_user AND operation=%s ORDER BY role FOR UPDATE",
        (row["id"],),
    ).fetchall()
    approved = {
        a["role"]
        for a in approvals
        if a["fingerprint"] == fingerprint(doc)
        and a["expires"] > now
        and not a["revoked"]
        and a["used"] == used
    }
    require(set(doc["roles"]) <= approved, "APPROVAL_REQUIRED")


def noop(_: str) -> None:
    pass


class Host:
    def __init__(self, deployment: Deployment, hook: Callable[[str], None] = noop):
        self.hook = hook
        self.dep = deployment
        self.db = store.connect(deployment.url)
        require(self.db.info.user == deployment.tenant, "TENANT")

    def close(self) -> None:
        self.db.close()

    def identity(self, token: Data, right: str, now: int) -> Data:
        require(type(now) is int and 0 <= now < 2**62, "CLOCK")
        try:
            return authenticate(self.dep.issuer, token, self.dep.tenant, right, now)
        except Refused:
            # Never echo a claimed identity or disclose a target on authentication failure.
            with store.transaction(self.db):
                store.audit(
                    self.db,
                    self.dep.audit,
                    dict(
                        tenant=self.dep.tenant,
                        principal="unknown",
                        agent="unknown",
                        actor="controller",
                    ),
                    "denials",
                    "DENIED",
                    {},
                    now,
                )
            raise

    def activate(self, token: Data, kind: str, now: int) -> Data:
        self.identity(token, "inspect", now)
        with store.transaction(self.db):
            policy = store.policy(self.db, exclusive=True)
            compose(policy).check("inspect")
            require(
                identifier(kind) in self.dep.contracts and kind in self.dep.installed,
                "UNREGISTERED",
            )
            report = guarantee(
                self.dep.contracts[kind],
                self.dep.installed[kind],
                self.dep.tenant,
                now,
                policy["attestedUntil"],
            )
            # A negative activation observation invalidates the old grants
            # even if the same proof bytes are restored on a different worker.
            if not report["eligible"]:
                self.db.execute("SELECT pg_advisory_xact_lock_shared(713005)")
                self.db.execute(
                    """INSERT INTO yodel.admission_controls
                    (tenant,scope,target,stopped,operator_name,evidence)
                    VALUES(current_user,'withdrawal',%s,false,current_user,%s)""",
                    (kind, digest(report)),
                )
            return report

    def inspect(self, token: Data, operation: str, now: int) -> Data:
        actor = self.identity(token, "inspect", now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("inspect")
            try:
                row = plan(self.db, identifier(operation))
                self.owner(actor, row)
            except Refused:
                store.audit(
                    self.db, self.dep.audit, actor, "denials", "INSPECT_DENIED", {}, now
                )
                return {"refused": "NOT_FOUND"}
            history = self.db.execute(
                "SELECT * FROM audit WHERE tenant=current_user AND aggregate=%s ORDER BY seq",
                (operation,),
            ).fetchall()
            store.audit(
                self.db,
                self.dep.audit,
                actor,
                "access:" + operation,
                "INSPECT",
                {},
                now,
            )
            view = store.rebuild(self.dep.audit, history)
            require(view["sequence"] == row["seq"], "AUDIT_GAP")
            return dict(
                view,
                owner=row["owner"],
                nextReview=row["next_review"],
                escalation=row["escalation"],
                review=fingerprint(row["document"]),
                roles=row["document"]["roles"],
                target=row["document"]["material"]["target"],
            )

    @staticmethod
    def owner(actor: Data, row: Data) -> None:
        require(
            row["principal"] == actor["principal"] and row["agent"] == actor["agent"],
            "SCOPE",
        )

    def submit(self, token: Data, command: Data, now: int) -> Data:
        return self.command(token, command, now, "submit")

    def approve(self, token: Data, command: Data, now: int) -> Data:
        return self.command(token, command, now, "approve")

    def approve_plan(self, token: Data, command: Data, now: int) -> Data:
        """Approve several reviewed operations with one answer, or none of them.

        `steps` gives the `operation`, `expected` sequence and `review` of each that
        needs this role. `review` is their `plan_review`, which the person was shown.
        """
        require(type(command) is dict and "steps" in command, "COMMAND")
        return self.command(token, command, now, "approve")

    def enforce(self, token: Data, command: Data, now: int) -> Data:
        return self.command(token, command, now, "reserve")

    def command(self, token: Data, command: Data, now: int, right: str) -> Data:
        actor = self.identity(token, right, now)
        required = (
            {"id", "expected", "objective", "subject"}
            if right == "submit"
            else {"id", "expected", "operation"}
        )
        if right == "approve":
            required.add("review")
        require(type(command) is dict, "COMMAND")
        # One answer may cover several operations. Every other command names one.
        bundle = right == "approve" and "steps" in command
        steps = [command]
        if bundle:
            steps = command["steps"]
            require(
                set(command) == {"id", "steps", "review"}
                and type(steps) is list
                and 2 <= len(steps) <= 16,
                "COMMAND",
            )
            identifier(command["id"])
            identifier(command["review"])
            required.remove("id")
        for step in steps:
            require(
                type(step) is dict
                and set(step) == required
                and type(step["expected"]) is int
                and 0 <= step["expected"] < 2**63,
                "COMMAND",
            )
            for key in required - {"expected"}:
                identifier(step[key])
        if bundle:
            require(
                len({s["operation"] for s in steps}) == len(steps)
                and command["review"] == plan_review(steps),
                "APPROVAL_MISMATCH",
            )
        auth = digest(
            [
                actor["issuer"],
                actor["principal"],
                actor["agent"],
                actor["actor"],
                actor["role"],
            ]
        )
        cmd = command["id"]
        signature = digest([right, command])
        db = self.db
        with store.transaction(db):
            control = store.policy(db)
            effective = compose(control)
            store.lock(db, "command:" + auth + ":" + cmd)
            saved = db.execute(
                "SELECT fingerprint,result FROM commands WHERE tenant=current_user AND actor=%s AND command_id=%s",
                (auth, cmd),
            ).fetchone()
            if saved:
                require(saved["fingerprint"] == signature, "ID_REUSE")
                effective.check(right)
                effective.check("inspect")
                require(
                    "inspect" in actor["principalRights"]
                    and "inspect" in actor["agentRights"],
                    "ENTITLEMENT",
                )
                return saved["result"]
            try:
                with db.transaction():
                    effective.check(right)
                    if right == "submit":
                        result = self.create(actor, command, control, now)
                    elif bundle:
                        # Take the locks in one order, whatever order the plan has.
                        for op in sorted(s["operation"] for s in steps):
                            plan(db, op)
                        result = dict(
                            steps=[
                                self.consent(
                                    actor, s, control, now, [auth, cmd, s["operation"]]
                                )
                                for s in steps
                            ]
                        )
                    elif right == "approve":
                        result = self.consent(actor, command, control, now, [auth, cmd])
                    else:
                        row = self.reviewed(actor, command)
                        valid(self.dep, db, row, control, now, used=False)
                        result = self.reserve(actor, row, control, now)
            except Refused as e:
                result = dict(refused=str(e))
                store.audit(
                    db,
                    self.dep.audit,
                    actor,
                    "denials",
                    "REFUSED",
                    dict(reason=str(e).split()[0], command=digest(cmd)),
                    now,
                )
                if str(e) == "FENCED" and right != "submit":
                    for step in steps:
                        self.release_fenced(actor, step["operation"], now)
            db.execute(
                "INSERT INTO commands(actor,command_id,fingerprint,result) VALUES(%s,%s,%s,%s)",
                (auth, cmd, signature, Jsonb(result)),
            )
            self.hook("BeforeControllerCommit")
        self.hook("AfterControllerCommit")
        return result

    def reviewed(self, actor: Data, command: Data) -> Data:
        """The operation a command names, if it is still as it was reviewed."""
        row = plan(self.db, command["operation"])
        self.owner(actor, row)
        require(command["expected"] == row["seq"], "VERSION_CONFLICT")
        require(row["phase"] == "REVIEWED", "STATE_CONFLICT")
        return row

    def consent(
        self, actor: Data, command: Data, control: Data, now: int, decision: list[str]
    ) -> Data:
        """Record a person's yes to one reviewed operation."""
        db, op = self.db, command["operation"]
        doc = self.reviewed(actor, command)["document"]
        contract = self.dep.contracts[doc["material"]["kind"]]
        own = {doc["authority"]["actor"], actor["principal"], actor["agent"]}
        require(
            actor["role"] in doc["roles"]
            and (
                actor["role"] not in contract.get("distinctRoles", [])
                or actor["actor"] not in own
            )
            and command["review"] == fingerprint(doc),
            "APPROVAL_MISMATCH",
        )
        check_generation(db, doc)
        require(not control["stops"], "STOPPED")
        require(now < doc["deadline"] and doc["policy"] == digest(control), "EXPIRED")
        added = db.execute(
            """INSERT INTO approvals(operation,role,decision,fingerprint,expires)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                op,
                actor["role"],
                digest(decision),
                command["review"],
                min(doc["deadline"], now + contract.get("approvalSeconds", 1800)),
            ),
        )
        require(added.rowcount == 1, "APPROVAL_EXISTS")
        return transition(
            db,
            op,
            "APPROVED",
            "REVIEWED",
            "NONE",
            "EMPTY",
            "OPEN",
            actor,
            self.dep.audit,
            now,
        )

    def revision(self, actor: Data, objective: str, expected: int) -> int:
        """Return the plan revision a submit may open for this objective.

        A new objective starts at revision 1. An existing objective may open the
        next revision only at its current sequence and only after its latest
        plan closed with no effect, for example after a stop fenced its review.
        """
        db = self.db
        created = db.execute(
            "INSERT INTO objectives(id,principal,agent) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
            (objective, actor["principal"], actor["agent"]),
        )
        if created.rowcount == 1:
            require(expected == 0, "VERSION_CONFLICT")
            return 1
        row = store.one(
            db,
            """SELECT a.principal,a.agent,a.seq,a.revision,o.phase
            FROM objectives a JOIN plans p ON (p.tenant,p.objective,p.revision)=(a.tenant,a.id,a.revision)
            JOIN operations o ON (o.tenant,o.id)=(p.tenant,p.operation)
            WHERE a.tenant=current_user AND a.id=%s FOR UPDATE OF a,o""",
            (objective,),
        )
        require(
            (row["principal"], row["agent"]) == (actor["principal"], actor["agent"])
            and expected == row["seq"]
            and row["phase"] == "RELEASED",
            "VERSION_CONFLICT",
        )
        revision = row["revision"] + 1
        db.execute(
            "UPDATE objectives SET revision=%s WHERE tenant=current_user AND id=%s",
            (revision, objective),
        )
        return revision

    def release_fenced(self, actor: Data, op: str, now: int) -> None:
        """Close a reviewed operation that a stop or withdrawal fenced.

        Its review can never be approved or reserved again. Releasing it lets
        the owner submit a fresh plan for the objective once admission resumes.
        """
        db = self.db
        try:
            with db.transaction():
                row = plan(db, op)
                self.owner(actor, row)
                require(row["phase"] == "REVIEWED", "STATE_CONFLICT")
                try:
                    check_generation(db, row["document"])
                except Refused as e:
                    if str(e) != "FENCED":
                        raise
                else:
                    return
                db.execute(
                    "UPDATE operations SET fence=fence+1 WHERE tenant=current_user AND id=%s",
                    (op,),
                )
                transition(
                    db,
                    op,
                    "FENCED",
                    "RELEASED",
                    "EXCLUDED",
                    "SETTLED",
                    "CLOSED",
                    actor,
                    self.dep.audit,
                    now,
                )
        except Refused:
            return

    @traced("plan")
    def create(self, actor: Data, command: Data, policy: Data, now: int) -> Data:
        db = self.db
        objective = command["objective"]
        subject = command["subject"]
        current = subject_row(db, subject)
        item = current["item"]
        require(
            item["principal"] == actor["principal"] and item["agent"] == actor["agent"],
            "SUBJECT",
        )
        require(
            not policy["stops"] and now < min(item["deadline"], policy["leaseUntil"]),
            "STOPPED",
        )
        generation = admission_generation(db, objective, item)
        revision = self.revision(actor, objective, command["expected"])
        op = digest([self.dep.tenant, objective, revision, subject, current["version"]])
        roles = sorted(set(item["roles"]) | compose(policy).roles)
        kind = item["kind"]
        require(
            kind in self.dep.contracts and kind in self.dep.installed, "UNREGISTERED"
        )
        require(
            set(item["payload"]) == set(self.dep.contracts[kind]["permittedFields"]),
            "PAYLOAD",
        )
        required_meters = {
            "local": ["writes"],
            "simulation": ["writes"],
            "search": ["reads", "disclosures"],
        }.get(kind, ["writes", "contacts", "disclosures"])
        require(
            all(item["costs"].get(m) == "1" for m in required_meters),
            "MANIFEST",
        )
        require(
            bool(item["engine"]) == (kind in {"dinner", "shopping", "returns"}),
            "MANIFEST",
        )
        if item["engine"]:
            reviewed = evaluated(
                kind, canonical(item["engine"]["snapshot"]), package_digest(kind)
            )
            candidate = reviewed["selected"]
            require(
                candidate == item["candidate"]
                and reviewed["operation"] == item["engine"]["operation"]
                and item["engine"]["snapshot"]["tenant"] == self.dep.tenant
                and item["engine"]["snapshot"]["principal"] == actor["principal"]
                and reviewed["fingerprint"] == item["engine"]["fingerprint"]
                and reviewed["decision"]["verdict"] in {"ALLOW", "NEEDS_APPROVAL"},
                "REVIEW_MISMATCH",
            )
            require(
                not reviewed["approvalRequired"] or "Principal" in roles,
                "APPROVAL_REQUIRED",
            )
            if kind == "returns":
                require(
                    item["costs"]["liability"] == candidate["fee"]
                    and candidate["line"]["id"] == candidate["intent"]["id"]
                    and item["deadline"] <= 172800
                    and type(item["payload"]["quantity"]) is int
                    and item["payload"]
                    == dict(
                        line=candidate["line"]["id"],
                        quantity=1,
                        reason="return",
                        destinationRef=candidate["payment"]["id"],
                    ),
                    "RETURN",
                )
            elif kind == "shopping":
                require(
                    item["costs"]["spend"] == candidate["total"]
                    and item["payload"]["quote"] == candidate["quote"]["id"]
                    and type(item["payload"]["quantity"]) is int
                    and item["payload"]["quantity"] == 1,
                    "QUOTE",
                )
            else:
                require(
                    item["costs"]["liability"] == candidate["fee"]
                    and item["payload"]["slot"] == candidate["slot"]["id"]
                    and item["payload"]["partySize"] == 4,
                    "SLOT",
                )
        report = guarantee(
            self.dep.contracts[kind],
            self.dep.installed[kind],
            self.dep.tenant,
            now,
            policy["attestedUntil"],
        )
        require(report["eligible"] and policy["guard"], "GUARANTEE_MISSING")
        doc = dict(
            tenant=self.dep.tenant,
            objective=objective,
            operation=op,
            revision=revision,
            plan=1,
            node="submit",
            material=item,
            subject=subject,
            version=current["version"],
            roles=roles,
            admissionGeneration=generation,
            policy=digest(policy),
            binding=digest(report),
            start=now,
            deadline=item["deadline"],
            authority=dict(
                issuer=actor["issuer"],
                principal=actor["principal"],
                agent=actor["agent"],
                actor=actor["actor"],
            ),
            payloadDigest=digest(item["payload"]),
        )
        db.execute(
            "INSERT INTO plans(objective,revision,operation,document,review) VALUES(%s,%s,%s,%s,%s)",
            (objective, revision, op, Jsonb(doc), sign(self.dep.review, doc)),
        )
        db.execute("INSERT INTO operations(id,phase) VALUES(%s,'REVIEWED')", (op,))
        db.execute("INSERT INTO outbox(operation,kind) VALUES(%s,'accepted')", (op,))
        result = transition(
            db,
            op,
            "ACCEPTED",
            "REVIEWED",
            "NONE",
            "EMPTY",
            "OPEN",
            actor,
            self.dep.audit,
            now,
        )
        return dict(result, review=fingerprint(doc), roles=roles)

    @traced("reserve")
    def reserve(self, actor: Data, row: Data, policy: Data, now: int) -> Data:
        db = self.db
        op = row["id"]
        doc = row["document"]
        item = doc["material"]
        store.claim(db, op, item["claims"], now, doc["deadline"])
        charges: dict[tuple[str, str], Decimal] = {}
        caps = compose(policy).caps
        for meter, value in item["costs"].items():
            cost = amount(value)
            if meter in caps:
                require(cost <= caps[meter][0], "BUDGET_EXHAUSTED " + caps[meter][1])
            charges["tenant", meter] = cost
        owners = dict(
            platform="platform",
            organization="organization",
            tenant="tenant",
            principal=row["principal"],
            delegation=digest([row["principal"], row["agent"]]),
            objective=row["objective"],
            action=op,
        )
        limits = {
            (budget_owner("root", row["objective"]), m): item["limits"][m]
            for m in item["costs"]
        }
        for scope, layer in policy["scopes"].items():
            for meter, limit in layer["caps"].items():
                if meter in item["costs"]:
                    limits[budget_owner(scope, owners[scope]), meter] = limit
        store.lock_budgets(db, sorted(set(charges) | set(limits)))
        for (owner, meter), limit in sorted(limits.items()):
            store.configure_budget(db, owner, meter, limit)
            charges[owner, meter] = amount(item["costs"][meter])
        store.reserve(db, op, charges)
        self.hook("BeforeApprovalUse")
        db.execute(
            "UPDATE approvals SET used=true WHERE tenant=current_user AND operation=%s",
            (op,),
        )
        self.hook("AfterApprovalUse")
        db.execute(
            "INSERT INTO grants(operation,reference,fence,expires) VALUES(%s,%s,%s,%s)",
            (op, secrets.token_hex(24), row["fence"], min(doc["deadline"], now + 60)),
        )
        db.execute("INSERT INTO outbox(operation,kind) VALUES(%s,'dispatch')", (op,))
        return transition(
            db,
            op,
            "RESERVED",
            "RESERVED",
            "NONE",
            "HELD",
            "OPEN",
            actor,
            self.dep.audit,
            now,
        )

    def drain(self, token: Data, now: int, limit: int = 100) -> list[str]:
        actor = self.identity(token, "inspect", now)
        require(type(limit) is int and 1 <= limit <= 1000, "LIMIT")
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("inspect")
            rows = self.db.execute(
                """WITH batch AS (SELECT tenant,operation FROM outbox WHERE tenant=current_user
                AND kind='accepted' AND NOT done AND operation IN
                (SELECT p.operation FROM plans p JOIN objectives a ON (p.tenant,p.objective)=(a.tenant,a.id)
                WHERE p.tenant=current_user AND a.principal=%s AND a.agent=%s) ORDER BY operation LIMIT %s FOR UPDATE SKIP LOCKED)
                UPDATE outbox o SET done=true FROM batch b WHERE o.tenant=b.tenant AND o.operation=b.operation
                AND o.kind='accepted' RETURNING o.operation""",
                (actor["principal"], actor["agent"], limit),
            ).fetchall()
            return [r["operation"] for r in rows]
