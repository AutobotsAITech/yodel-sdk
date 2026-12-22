# @since 99
# Template for test_refund.py. repo.py keeps the blocks that match a revision and
# fills in POLICY. This block never matches.
# ruff: noqa: F811, F821
# @end
"""Tests for the refund rules. Times are in minutes and amounts in cents."""

import copy

from refund import decide

HOME = {"order": "order-1", "line": "line-1", "destination": "card-1"}


def view(paid=80_00, **changes):
    """A refund that is ready to send."""
    data = {
        "now": 100,
        "policy": POLICY,
        "refund": {**HOME, "paid": paid, "method": "card"},
        "returned": {"order": "order-1", "line": "line-1", "complete": True},
        "approvals": [],
        "operations": [],
        "receipts": [],
        # @since 6
        "reversals": [],
        # @end
    }
    data.update(changes)
    return copy.deepcopy(data)


def operation(**changes):
    base = {**HOME, "id": "op-1", "amount": 80_00, "policy": POLICY}
    return {**base, "sent": 90, "reply": "accepted", "lookups": 0, **changes}


def receipt(**changes):
    base = {**HOME, "schema": 1, "operation": "op-1", "amount": 80_00, "final": True}
    # @since 2
    base["trace"] = "bank-1"
    # @end
    # @since 3
    base["walletCredit"] = ""
    # @end
    # @since 5
    base.update(posting="posting-1", closed=False)
    # @end
    # @since 7
    base["unknownAmount"] = False
    # @end
    return {**base, **changes}


def approval(amount, **changes):
    base = {**HOME, "id": "ap-1", "amount": amount, "state": "granted"}
    return {**base, "granted": 90, "used": None, "policy": POLICY, **changes}


def submit(amount, approval=None):
    return {"do": "submit", **HOME, "amount": amount, "approval": approval}


def ask(amount):
    return {"do": "ask", **HOME, "amount": amount}


def report(status):
    return {"do": "report", "status": status}


REVIEW = {"do": "review"}


def after(*receipts, op=None, **changes):
    """The decision once an operation has been sent."""
    changes = {"operations": [operation(**(op or {}))], **changes}
    return decide(view(receipts=list(receipts), **changes))


# Before sending


def test_waits_for_the_return():
    assert decide(view(returned=None)) == report("pending")


def test_waits_for_a_complete_return():
    back = {"order": "order-1", "line": "line-1", "complete": False}
    assert decide(view(returned=back)) == report("pending")


def test_ignores_a_return_for_another_line():
    back = {"order": "order-1", "line": "line-2", "complete": True}
    assert decide(view(returned=back)) == report("pending")


def test_sends_a_small_refund_without_approval():
    assert decide(view()) == submit(80_00)


# @until 0
def test_approval_threshold():
    assert decide(view(200_00)) == submit(200_00)
    assert decide(view(200_01)) == ask(200_01)


# @end
# @since 1
def test_approval_threshold():
    assert decide(view(100_00)) == submit(100_00)
    assert decide(view(100_01)) == ask(100_01)


# @end
def test_uses_a_valid_approval():
    result = decide(view(300_00, approvals=[approval(300_00)]))
    assert result == submit(300_00, "ap-1")


def test_approval_expires_after_30_minutes():
    fresh = approval(300_00, granted=71)
    stale = approval(300_00, granted=70)
    assert decide(view(300_00, approvals=[fresh])) == submit(300_00, "ap-1")
    assert decide(view(300_00, approvals=[stale])) == ask(300_00)


def test_approval_is_only_for_the_same_terms():
    other = approval(299_99)
    assert decide(view(300_00, approvals=[other])) == ask(300_00)


def test_approval_works_once_and_can_be_revoked():
    used = approval(300_00, used="op-9")
    revoked = approval(300_00, state="revoked")
    assert decide(view(300_00, approvals=[used])) == ask(300_00)
    assert decide(view(300_00, approvals=[revoked])) == ask(300_00)


def test_waits_for_the_supervisor():
    waiting = approval(300_00, state="requested", granted=None)
    assert decide(view(300_00, approvals=[waiting])) == report("pending")


def test_reports_a_declined_request():
    declined = approval(300_00, state="declined", granted=None)
    assert decide(view(300_00, approvals=[declined])) == report("declined")


# @since 8
def test_approval_from_an_earlier_policy_does_not_count():
    old = approval(300_00, policy=POLICY - 1)
    assert decide(view(300_00, approvals=[old])) == ask(300_00)


# @end
# After sending


def test_never_sends_twice():
    assert after() == report("pending")


def test_a_final_receipt_settles_the_refund():
    assert after(receipt()) == report("success")


def test_a_receipt_that_is_not_final_does_not_settle():
    assert after(receipt(final=False)) == report("pending")


def test_identical_receipts_count_once():
    assert after(receipt(), receipt()) == report("success")


def test_a_receipt_for_another_account_does_not_count():
    assert after(receipt(destination="card-2")) == report("pending")


# @until 4
def test_a_different_amount_goes_to_review():
    assert after(receipt(amount=79_99)) == REVIEW


def test_two_different_receipts_go_to_review():
    assert after(receipt(), receipt(amount=1)) == REVIEW


# @end
def test_an_unsupported_schema_goes_to_review():
    assert after(receipt(schema=9)) == REVIEW


def test_looks_up_a_lost_operation_three_times():
    lost = {"reply": "lost", "lookups": 2}
    assert after(op=lost) == {"do": "lookup", "operation": "op-1"}
    assert after(op={**lost, "lookups": 3}) == REVIEW


def test_a_pending_receipt_shows_the_operation_arrived():
    assert after(receipt(final=False), op={"reply": "lost"}) == report("pending")


# @since 2
def test_a_card_receipt_needs_a_trace():
    assert after(receipt(trace="")) == report("pending")


# @end
# @since 3
def wallet(**changes):
    return after(
        receipt(**changes),
        refund={**HOME, "paid": 80_00, "method": "wallet"},
    )


def test_a_wallet_receipt_needs_a_credit_reference():
    assert wallet(trace="", walletCredit="credit-1") == report("success")
    assert wallet(trace="") == report("pending")


def test_a_card_receipt_still_needs_a_trace():
    result = after(receipt(trace="", walletCredit="credit-1"))
    assert result == report("pending")


# @end
# @since 4
def receipt2(value=80_00, currency="USD", state="SETTLED", trace="bank-1", **changes):
    """A receipt in schema 2."""
    base = receipt(schema=2)
    for name in ("amount", "final", "trace", "walletCredit"):
        del base[name]
    base["money"] = {"value": value, "currency": currency}
    base["state"] = state
    base["settlement"] = {"trace": trace, "walletCredit": ""}
    return {**base, **changes}


def test_schema_2_receipts():
    assert after(receipt2()) == report("success")
    assert after(receipt2(currency="CAD")) == report("pending")
    assert after(receipt2(state="PENDING")) == report("pending")
    assert after(receipt2(trace="")) == report("pending")


# @end
# @since 5
def test_postings_add_up():
    first = receipt(amount=30_00)
    second = receipt(amount=50_00, posting="posting-2")
    assert after(first) == report("pending")
    assert after(first, second) == report("success")


def test_postings_that_add_up_to_more_go_to_review():
    more = receipt(amount=1, posting="posting-2")
    assert after(receipt(), more) == REVIEW


def test_sends_the_remainder_once_closed():
    assert after(receipt(amount=30_00, closed=True)) == submit(50_00)


def test_the_remainder_needs_approval_when_the_full_refund_does():
    part = receipt(amount=290_00, closed=True)
    result = after(
        part,
        op={"amount": 300_00},
        refund={**HOME, "paid": 300_00, "method": "card"},
    )
    assert result == ask(10_00)


def test_a_remainder_that_closes_short_goes_to_review():
    first = receipt(amount=30_00, closed=True)
    second = receipt(operation="op-2", amount=1, posting="posting-2", closed=True)
    ops = [operation(), operation(id="op-2", amount=50_00)]
    assert after(first, second, operations=ops) == REVIEW


# @end
# @since 6
def reversal(amount=80_00, **changes):
    base = {"operation": "op-1", "posting": "posting-1", "amount": amount}
    return {**base, "final": True, **changes}


def test_a_final_reversal_needs_a_replacement():
    assert after(receipt(), reversals=[reversal()]) == submit(80_00)
    waiting = reversal(final=False)
    assert after(receipt(), reversals=[waiting]) == report("success")


def test_stays_reopened_until_the_replacement_settles():
    ops = [operation(), operation(id="op-2")]
    paid = receipt(operation="op-2", posting="posting-2")
    undone = [reversal()]
    assert after(receipt(), operations=ops, reversals=undone) == report("reopened")
    result = after(receipt(), paid, operations=ops, reversals=undone)
    assert result == report("success")


def test_a_short_close_with_a_reversal_goes_to_review():
    part = receipt(amount=30_00, closed=True)
    assert after(part, reversals=[reversal(30_00)]) == REVIEW


# @end
# @since 7
def test_an_unknown_amount_is_looked_up_three_times():
    known = receipt(amount=30_00)
    vague = receipt(posting="posting-2", unknownAmount=True)
    result = after(known, vague, op={"lookups": 2})
    assert result == {"do": "lookup", "operation": "op-1"}
    result = after(known, vague, op={"lookups": 3})
    assert result == {"do": "review", "confirmed": 30_00}


# @end
# @since 8
def test_an_operation_settles_under_the_policy_it_was_sent_under():
    assert after(receipt(trace=""), op={"policy": 1}) == report("success")
    assert after(receipt(trace=""), op={"policy": 2}) == report("pending")


def test_an_operation_without_a_policy_goes_to_review():
    assert after(receipt(), op={"policy": None}) == REVIEW


# @end
