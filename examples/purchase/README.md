# Your first policy

An assistant buys one item for a customer. It may spend up to $100 on its own,
asks the buyer above that, and never spends more than $300.

```sh
yodel init orders --template purchase
cd orders
yodel check
yodel test
```

| File | What it holds |
| --- | --- |
| `module.yodel` | The rules. Edit this one first |
| `exports.json` | The records, roles, issuers and connector the rules can name |
| `yodel.lock` | A hash of the exports. After you change them, run `yodel lock` |
| `cases.json` | A starting situation and what should happen when it changes |
| `yodel.toml` | The project's name |

## Ask for a decision

Load the policy once and keep it. `snapshot` takes what your host knows. Look
these values up yourself and never copy them from the model's reply, apart from
the proposals.

```python
from datetime import datetime, timedelta, timezone
import yodel

now = datetime.now(timezone.utc)
purchase = dict(id="P1", type="Purchase", tenant="acme", catalog="example")
offer = dict(id="A", intent=purchase, item="kettle", quantity="1",
             total="120", delivery="172800000")

with yodel.load("orders") as policy:
    snapshot = policy.snapshot(
        tenant="acme",
        principal="ana",
        request=dict(subject=purchase, item="kettle"),
        candidates=[offer],
        facts=dict(Current=policy.fact("Current", [offer], at=now)),
        usage=policy.usage(writes=0),
        history=dict(clear=True, verified=False),
        now=now,
        deadline=now + timedelta(hours=1),
        trusted=True,
    )
    result = policy.evaluate(snapshot)
    print(result["decision"]["verdict"])  # NEEDS_APPROVAL

    # Ana says yes to exactly this offer.
    snapshot["approvals"] = [policy.approval(result, "Buyer", at=now)]
    print(policy.authorize(snapshot)["verdict"])  # ALLOW
```

Amounts and counts are strings, so nothing is rounded on the way in. Durations
are in milliseconds.

## Review a change

Copy `module.yodel` to `new.yodel`, raise a limit, then compare them.

```sh
yodel diff . new.yodel
yodel diff . new.yodel --fail-on looser
```

The first lists each rule that moved and whether it got looser or tighter. The
second also exits with an error if any got looser, which suits a CI job.
