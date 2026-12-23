# How to write a test scenario

A scenario is JSON. A simulator plays it against the refund assistant and compares what
really happened with `expect`. Times are minutes since 10:00 on a Monday, and can be
fractions. Money is a string such as `"90"` or `"100.01"` (no trailing zeros after the point).

```json
{
  "name": "a manager says yes to a larger refund",
  "lines": {"L1": {"paid": "300"}},
  "jobs": {"a": {"line": "L1", "proposal": {"line": "L1", "amount": "300"}}},
  "answers": {"a": [{"at": 10, "yes": true}]},
  "expect": {"paid": ["300"], "reports": {"a": "refunded"}}
}
```

| Field | Meaning |
| --- | --- |
| `lines` | The order system's records by ID. `paid` is required. Defaults: `refunded` "0", `owner` "ana", `tenant` "acme", `payment` "card-1111", `delivered` 5 (days ago, can be a fraction) |
| `jobs` | Refund requests by name. `line` is what the customer asked about. `proposal` is what the model wrote: `line`, `amount`, `payment` (default "card-1111") and optionally `refunded`, its claim about earlier refunds. Defaults: `customer` "ana", `tenant` "acme", `at` 0 |
| `answers` | What the manager says to each question about a job, in order. `at` is when (it has to be after the question), `yes` is the answer, `back` is when a yes is taken back, if ever |
| `provider` | What the provider does with each send, in order across all jobs. `reply`: "accepted" (default), "refused" or "lost". `pays`: false if it never pays. `arrives`: minutes until the provider gets it (0). `posts`: minutes after that until the ledger entry posts (0), or null for never. `reverses`: minutes after arrival until it is reversed. `amount`, `payment`, `line`: what the receipt shows if different from what was sent |
| `events` | Things that happen at a time: `{"at": 5, "line": "L1", "set": {"refunded": "300"}}` changes the order system, `{"at": 5, "job": "a", "proposal": {...}}` replaces the model's proposal, `{"at": 5, "restart": true}` restarts the worker |
| `down` | Periods with no worker running, as `[[from, to]]` |
| `stalls` | `{"2": 10}` makes the second order-system lookup of the whole scenario take 10 minutes. A plain small refund does two lookups, one at the start and one just before sending |
| `crash_after_send` | `1` kills the process right after the provider gets the first send. It restarts at once |
| `expect.paid` | The amounts the provider was asked to pay and did pay, in order. `[]` for none |
| `expect.reports` | For each job: "refunded", "refused", "handed over" (a person has to settle it) or "waiting" (still waiting for a manager) |

A worker looks at every open job at each listed time and 0.2, 1, 2, 5, 10, 30, 60 and 240
minutes after it. After a send it traces at those moments, at most 5 times in total. If a yes
has expired or the terms changed, the assistant asks the manager again. If it asks and nobody
answers, the job is "waiting". A provider that refuses gives "refused".
