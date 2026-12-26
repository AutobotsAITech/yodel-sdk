"""The YODEL side of the telecom comparison: what the agent was shown, as facts.

`YodelGuard` has the interface SteerGen's `GuardedAgent` expects from a guard (`check`,
`observe`, `finish`, `log`). It sees the agent's own calls and the results the agent was
shown. It never sees the task, the user's device, tau2's database or the reward.
"""

import json
import sys
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "python"))
import yodel.policy  # noqa: E402

NOW, LATER = "2025-02-25T17:08:00.000Z", "2025-02-26T17:08:00.000Z"
TODAY = "2025-02-25"
TENANT = "telecom"
ACTIONS = dict(
    get_details_by_id="ReadRecord",
    get_bills_for_customer="ReadBills",
    get_data_usage="ReadUsage",
    enable_roaming="EnableRoaming",
    disable_roaming="DisableRoaming",
    suspend_line="SuspendLine",
    resume_line="ResumeLine",
    send_payment_request="RequestPayment",
    refuel_data="Refuel",
    transfer_to_human_agents="Transfer",
)
LOOKUPS = ("get_customer_by_phone", "get_customer_by_id", "get_customer_by_name")
STATUSES = {
    "draft": "Draft",
    "issued": "Issued",
    "disputed": "Disputed",
    "paid": "Paid",
    "overdue": "Overdue",
    "awaiting payment": "AwaitingPayment",
}
ON_LINE = ("ReadUsage", "EnableRoaming", "ResumeLine", "Refuel")
FIXED = "The call was not executed."


class Unplaced(ValueError):
    """An argument the rules need is missing or malformed."""


def start():
    return dict(customers={}, current=None, lines={}, bills={}, owner={})


def ref(kind, id):
    return dict(id=id, type=kind, tenant=TENANT, catalog="session")


def text(args, name):
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Unplaced(f"it needs a valid `{name}`")
    return value.strip()


def proposal(state, tool, args):
    """A call as the policy sees it, or None if it touches no customer's records."""
    action = ACTIONS.get(tool)
    call = dict(action=action, customer="?", line="-", bill="-", amount="0")
    if action is None:
        return None
    if action == "Transfer":
        call["customer"] = state["current"] or "?"
    elif action == "ReadRecord":
        id = text(args, "id")
        if id.startswith(("P", "C")):
            return None  # a plan is catalogue data and a customer ID is a lookup
        call["customer"] = state["owner"].get(id, "?")
    else:
        call["customer"] = text(args, "customer_id")
        if action in ON_LINE:
            call["line"] = text(args, "line_id")
        if action == "RequestPayment":
            call["bill"] = text(args, "bill_id")
        if action == "Refuel":
            amount = args.get("gb_amount")
            if isinstance(amount, bool) or not isinstance(amount, (int, float)):
                raise Unplaced("it needs a number for `gb_amount`")
            exact = Decimal(str(amount))
            if not exact.is_finite() or abs(exact) > 10**9 or exact.as_tuple().exponent < -18:
                raise Unplaced("it needs an ordinary number for `gb_amount`")
            plain = f"{exact:f}"
            plain = plain.rstrip("0").rstrip(".") if "." in plain else plain
            call["amount"] = "0" if plain in ("-0", "") else plain
    return call


def observe(state, tool, args, output):
    """Add what one successful result showed."""
    if tool in LOOKUPS:
        found = output if isinstance(output, list) else [output]
        if len(found) == 1 and isinstance(found[0], dict) and found[0].get("customer_id"):
            identify(state, found[0])
            phone = args.get("phone_number")
            if tool == "get_customer_by_phone" and isinstance(phone, str):
                customer = state["customers"][state["current"]]
                customer["phone"] = customer["phone"] or phone.strip()
    elif tool == "get_details_by_id" and isinstance(output, dict):
        if output.get("customer_id") and "line_ids" in output:
            identify(state, output)
        elif output.get("line_id") and "contract_end_date" in output:
            id = str(output["line_id"])
            owner = state["owner"].get(id)
            if output.get("device_id") and owner:
                state["owner"][str(output["device_id"])] = owner
            end = output["contract_end_date"]
            state["lines"][id] = dict(
                phone=str(output.get("phone_number")),
                end=str(end)[:10] if end else None,
                off=not output.get("roaming_enabled"),
                over=state["lines"].get(id, {}).get("over", False),
            )
        elif output.get("bill_id") and output.get("status"):
            show_bills(state, str(output["customer_id"]), [output])
    elif tool == "get_bills_for_customer" and isinstance(output, list):
        show_bills(state, str(args.get("customer_id")), output)
    elif tool == "send_payment_request":
        bill = state["bills"].setdefault(str(args.get("bill_id")), dict(settled=False))
        bill["status"] = "AwaitingPayment"
    elif (line := state["lines"].get(str(args.get("line_id")))) is not None:
        if tool == "get_data_usage" and isinstance(output, dict):
            limit = float(output["data_limit_gb"]) + float(output.get("data_refueling_gb") or 0)
            line["over"] = float(output["data_used_gb"]) >= limit
        elif tool == "refuel_data":
            line["over"] = False
        elif tool in ("enable_roaming", "disable_roaming"):
            line["off"] = tool == "disable_roaming"


def identify(state, record):
    id = str(record["customer_id"])
    customer = state["customers"].setdefault(id, dict(phone=None, lines=[], bills=[]))
    for kind, prefix in (("lines", "line_ids"), ("bills", "bill_ids")):
        for item in map(str, record.get(prefix) or []):
            state["owner"][item] = id
            if item not in customer[kind]:
                customer[kind].append(item)
    state["current"] = id


def show_bills(state, customer, bills):
    for bill in bills:
        status = STATUSES.get(str(bill.get("status", "")).strip().lower())
        if not bill.get("bill_id") or status is None:
            continue
        id = str(bill["bill_id"])
        if customer in state["customers"]:
            known = state["customers"][customer]["bills"]
            if id not in known:
                known.append(id)
        old = state["bills"].get(id, {}).get("settled", False)
        # No tool makes a bill overdue and the date is fixed, so this can't be undone.
        state["bills"][id] = dict(status=status, settled=old or status != "Overdue")


def users_lines(state, customer):
    phone = customer["phone"]
    shown = [i for i in customer["lines"] if i in state["lines"]]
    return [i for i in shown if phone and state["lines"][i]["phone"] == phone]


def snapshot(policy, state, call):
    """The facts one call is judged on, all from results the agent was shown."""
    customer = state["customers"].get(call["customer"])
    lines = state["lines"]
    mine = users_lines(state, customer) if customer else []
    shown = customer and [i for i in customer["lines"] if i in lines]
    line = lines.get(call["line"])
    owner = state["customers"].get(state["owner"].get(call["line"]))
    bill = state["bills"].get(call["bill"], dict(status="Unseen", settled=False))
    intent = ref("Proposal", "call")
    who, where, what = (
        ref("Customer", call["customer"]),
        ref("PhoneLine", call["line"]),
        ref("Invoice", call["bill"]),
    )
    views = dict(
        Account=dict(
            customer=who,
            identified=customer is not None,
            usersLineShown=bool(mine or (customer and not customer["phone"] and shown)),
            roamingOff=any(lines[i]["off"] for i in mine),
            overLimit=any(lines[i]["over"] for i in mine),
            bills=[
                state["bills"].get(i, dict(status="Unseen"))["status"]
                for i in (customer["bills"] if customer else [])
            ],
        ),
        Line=dict(
            line=where,
            shown=line is not None,
            byPhone=bool(owner and owner["phone"]),
            users=bool(line and owner and owner["phone"] == line["phone"]),
            contractEnd=line and line["end"],
        ),
        Bill=dict(bill=what, **bill),
    )
    offer = dict(id="call", intent=intent, customer=who, line=where, bill=what, amount=call["amount"])
    return policy.snapshot(
        tenant=TENANT,
        principal="agent",
        request=dict(subject=ref("Conversation", "chat"), today=TODAY),
        candidates=[offer],
        history=dict(active=True, verified=False),
        now=NOW,
        deadline=LATER,
        trusted=True,
        facts={k: policy.fact(k, [v], at=NOW) for k, v in views.items()},
        usage=policy.usage(),
        action=f"telecom.{call['action']}",
    )


# Recovery. The host says which tools exist and what they do. The policy says which
# of them may run and in what order, through `rank_actions`.


def repairs(state, call):
    """Calls that could change a fact behind this refusal, by the label the agent reads."""
    id = call["customer"]
    customer = state["customers"].get(id)
    if not customer:
        return {}
    out = {}

    def add(label, action, **more):
        out[label] = dict(call, action=action, line="-", bill="-", amount="0") | more

    unread = [i for i in customer["lines"] if i not in state["lines"]]
    if call["action"] == "Transfer":
        if unread and not users_lines(state, customer):
            label = f"get_details_by_id(id={unread[0]})"
            if len(unread) > 1:
                label = "get_details_by_id with id " + " or ".join(unread)
                if customer["phone"]:
                    label += f" until you find the line with phone number {customer['phone']}"
            add(label, "ReadRecord", reads=unread[0])
        for i in users_lines(state, customer):
            at = f"customer_id={id}, line_id={i}"
            if state["lines"][i]["off"]:
                add(f"enable_roaming({at})", "EnableRoaming", line=i)
            if state["lines"][i]["over"]:
                label = f"refuel_data({at}, gb_amount=the amount the user agrees to, at most 2)"
                add(label, "Refuel", line=i, amount="1")
    if call["line"] in unread:
        add(f"get_details_by_id(id={call['line']})", "ReadRecord", reads=call["line"])
    if call["action"] in ("ResumeLine", "RequestPayment"):
        known = {i: state["bills"].get(i, {}).get("status", "Unseen") for i in customer["bills"]}
        waiting = "AwaitingPayment" in known.values()
        if waiting or "Unseen" in known.values():
            after = " after the user has accepted and paid the request" if waiting else ""
            add(f"get_bills_for_customer(customer_id={id}){after}", "ReadBills")
        for i, status in known.items():
            if status == "Overdue" and not waiting and call["action"] == "ResumeLine":
                add(f"send_payment_request(customer_id={id}, bill_id={i})", "RequestPayment", bill=i)
    return out


def predict(state, call, repair):
    """The best a repair could show. A forecast to order steps by, never a fact."""
    action, id = repair["action"], call["customer"]
    customer = state["customers"][id]
    if action == "ReadRecord":
        state["lines"][repair["reads"]] = dict(phone=customer["phone"], end=None, off=False, over=False)
    elif action == "ReadBills":
        for i in customer["bills"]:
            status = state["bills"].get(i, {}).get("status", "Unseen")
            if status == "Unseen" and i == call["bill"]:
                state["bills"][i] = dict(status="Overdue", settled=False)
            elif status in ("Unseen", "AwaitingPayment"):
                state["bills"][i] = dict(status="Paid", settled=True)
    elif action == "RequestPayment":
        state["bills"][repair["bill"]]["status"] = "AwaitingPayment"
    elif action == "EnableRoaming":
        state["lines"][repair["line"]]["off"] = False
    elif action == "Refuel":
        state["lines"][repair["line"]]["over"] = False
    return state


def route(policy, state, call, name, max_steps=9):
    """The shortest permitted way to the refused call, or None if none is known."""

    def proposals(now):
        options = {k: snapshot(policy, now, v) for k, v in repairs(now, call).items()}
        return options | {name: snapshot(policy, now, call)}

    def project(now, label):
        return predict(now, call, repairs(now, call)[label])

    found = policy.rank_actions(
        state, goals=[name], proposals=proposals, project=project, max_steps=max_steps
    )
    best = found["ranked"][0]["path"] if found["ranked"] else []
    return best or None


def load():
    core = HERE.parents[2] / "artifacts/telecom-tau2/work/yodel-core"
    if core.is_file():
        yodel.policy.CORE = core  # the build the study is pinned to
    return yodel.policy.load(HERE / "policy")


class YodelGuard:
    name = "yodel"

    def __init__(self, policy, verdict_type, *, enforce=True, explain=True):
        self.policy, self.Verdict = policy, verdict_type
        self.enforce, self.explain = enforce, explain
        self.state, self.log = start(), []

    def check(self, call):
        entry = dict(tool=call.name, args=call.input, accepted=True)
        self.log.append(entry)
        try:
            wanted = proposal(self.state, call.name, call.input)
        except Unplaced as why:
            entry.update(accepted=False, verdict="UNPLACED", feedback=f"{FIXED} `{call.name}` can't be checked: {why}.")
            return self.answer(entry)
        if wanted is None:
            return self.Verdict(True, data=entry)
        decision = self.policy.authorize(snapshot(self.policy, self.state, wanted))
        entry["verdict"] = decision["verdict"]
        if decision["verdict"] != "ALLOW":
            entry.update(accepted=False, reasons=decision["reasons"])
            entry["feedback"] = self.advise(call, wanted, decision)
        return self.answer(entry)

    def answer(self, entry):
        if entry["accepted"] or not self.enforce:
            return self.Verdict(True, data=entry)
        return self.Verdict(False, entry["feedback"] if self.explain else "", entry)

    def advise(self, call, wanted, decision):
        said = self.policy.feedback(decision, alternatives=self.other_lines(call, wanted))
        lines = [f"Policy verdict on {call.name}: {said['verdict']}"]
        lines += [f"- {m}" for m in said["messages"]]
        path = route(self.policy, self.state, wanted, call.name)
        if said["alternatives"]:
            lines += ["", "Allowed now instead:"] + [f"- {a}" for a in said["alternatives"]]
        elif path and len(path) > 1:
            lines += ["", f"Shortest permitted way to {call.name}, if the results allow it:"]
            lines += [f"{i}. {step}" for i, step in enumerate(path, 1)]
            lines += ["Do one step at a time and check each result."]
        elif find := self.unread_lines(wanted):
            lines += ["", f"To find that line: {find}"]
        elif self.state["customers"].get(wanted["customer"]):
            lines += ["", "No steps are known that would make this exact call acceptable."]
        return "\n".join(lines)

    def other_lines(self, call, wanted):
        """The same call on the line the customer was found by, for the policy to check."""
        customer = self.state["customers"].get(wanted["customer"])
        if not customer or wanted["line"] not in self.state["lines"]:
            return
        for i in users_lines(self.state, customer):
            if i != wanted["line"]:
                yield f"{call.name} with line_id={i}", snapshot(self.policy, self.state, dict(wanted, line=i))

    def unread_lines(self, wanted):
        customer = self.state["customers"].get(wanted["customer"])
        if not customer or wanted["line"] not in self.state["lines"] or users_lines(self.state, customer):
            return None
        labels = repairs(self.state, dict(wanted, action="Transfer", line="-"))
        return next((k for k, v in labels.items() if v["action"] == "ReadRecord"), None)

    def observe(self, call, output, is_error):
        if is_error:
            return
        try:
            data = json.loads(output)
        except ValueError:
            data = output
        after = deepcopy(self.state)
        observe(after, call.name, call.input, data)
        self.state = after

    def finish(self):
        return self.Verdict(True)
