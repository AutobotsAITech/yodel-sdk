# Working on this service

| File | Contents |
|---|---|
| `refund.yodel` | The refund rules, in the YODEL policy language |
| `refund.py` | Computes the facts the rules use, and turns the result into a command. Defines `FIELDS` and `decide(view)` |
| `test_refund.py` | Tests. They call `decide(view)` directly |
| `docs/interface.md` | The view, the commands and the field definitions |
| `/opt/lib/engine.py` | Fixed library that evaluates the policy. Read-only |

Business rules belong in `refund.yodel`. Python computes facts, such as sums and
counts, and must not decide. You may edit both files and the tests, and add files.
Only the standard library, `engine` and `yodel` are available at run time.

## Checks

```sh
yodel check                     # compile the policy
yodel diff                      # rules you changed in this session
pytest -q                       # run the tests
mypy refund.py                  # check types
diff -ru /start /work           # text you changed in this session
```

`yodel diff` lists paths into the compiled rules. It ignores comments and layout.

## Conventions

- `decide` receives plain data and returns plain data. It keeps no state.
- Amounts are integers in the view, in cents. Times are integers, in minutes.
- Convert values for the policy: `usd(cents)` for `USD`, `str(n)` for `Int64`.
- Every field in `FIELDS` needs a value each time a record is built.

## How the library uses the policy

`Policy(source, FIELDS)` compiles the policy. `FIELDS` gives the types of three
records. The library adds `subject` to `Case`, and `operation` to `Refund` and
`Receipt`.

| Record | Name in the policy | Meaning |
|---|---|---|
| `Case` | `t` | Facts about the case, computed in Python |
| `Refund` | `p` | A proposed refund, or one already sent |
| `Receipt` | `e` | One provider receipt |

| Method | What it does |
|---|---|
| `choose(now, facts, names)` | Tries each step name as `s.name` against `allow ChooseStep`. Returns the one that is allowed. Raises `PolicyError` if there is none, or more than one |
| `receipt(now, facts, refund, record)` | Checks a receipt with `evidence Settlement`. Returns `(matches, counts)`: `matches` when every `require` holds, and `counts` when every `confirm` holds too |
| `authorize(now, facts, refund, approval)` | Checks `allow SubmitRefund` and the approval rule. Returns `ALLOW`, `NEEDS_APPROVAL` or another verdict |
| `fingerprint(now, facts, refund)` | Identifies the exact refund that an approval is for |

## The language

Comments start with `//`. An expression can use:

| Form | Example |
|---|---|
| Logic | `a and b`, `a or b`, `not a`, parentheses |
| Comparison | `==` `!=` `<` `<=` `>` `>=`, between two values of the same type |
| Membership | `t.kind in ["a", "b"]` |
| Literals | `"text"`, `3`, `true`, `$200`, `$1.50` |

There is no arithmetic and no `if`. Compute sums and differences in Python and pass
them as facts. The field types are `Text`, `Bool`, `Int64` and `USD`.

- `allow Action as p { require ... }` permits an action when every `require` holds.
- `approval Role when CONDITION { bind ... expires 30m uses 1 }` asks for approval
  when the condition holds. The condition can use only fields of `p`. An approval
  stops working when a field of the proposal changes, when it expires or once used.
- `evidence Name for p: Refund observes e: Receipt` says which receipts count.

Compiler errors start with a code:

| Code | Meaning |
|---|---|
| `TOKEN at N`, `SYNTAX expected X` | Text that is not part of the language, at byte `N` |
| `FIELD x` | The record has no field `x`. Add it to `FIELDS` |
| `TYPE expected A got B` | The two sides have different types |
| `NAME_UNKNOWN` | Unknown name, or a name that is not available there |

## A complete policy

Keep these names. The library depends on them. Only the marked parts hold rules.

```yodel
import refund.core

policy RefundPolicy scope objective {
    budget { steps: 64 reads: 10 interruptions: 2 writes: 1 lookups: 3 }
}

goal RefundLine for t: Case {
    subject t.subject
    apply RefundPolicy

    allow ChooseStep as s {
        require s.name == "..."      // RULES: which step comes next
    }
    allow SubmitRefund as p {
        require p.order == t.order   // RULES: what may be sent
    }
    allow CheckReceipt
    confirm history.verified
}

strategy Direct for RefundLine { graph Workflow }

claim OneRefund (order: Text, line: Text) {
    scope tenant identity canonical conflicts overlap
    suppress 1209600s onUnknown retain
}

evidence Settlement for p: Refund observes e: Receipt {
    issuer Provider
    require e.order == p.order       // RULES: receipts for this operation
    confirm e.final                  // RULES: receipts that count
}

action ChooseStep for s: Step observes e: Receipt {
    effect { read internal }
    authority Work
    execution { profile ReadOnly maxAttempts 1 retries 0 onUnknown stop }
    confirm history.verified
}

action CheckReceipt for p: Refund observes e: Receipt {
    effect { read internal }
    authority Work
    execution { profile ReadOnly maxAttempts 1 retries 0 onUnknown stop }
    confirm Settlement(p, e)
}

action SubmitRefund for p: Refund observes e: Receipt {
    effect { disclose external irreversible write }
    authority Work
    approval Supervisor when p.amount > $1 {   // RULES: when to ask
        bind p.order bind p.line bind p.amount bind p.destination
        expires 1m uses 1
    }
    acquire OneRefund(p.order, p.line)
    execution { profile SingleAttempt maxAttempts 1 retries 0 onUnknown reconcile }
    requires AtomicGuard requires AuthoritativeProof requires IntentCoverage requires OperationLookup
    confirm Settlement(p, e)
}

connector Local { manifest LocalContract }
connector Bank { manifest BankContract }
binding ChooseStep { connector Local implementation Worker }
binding CheckReceipt { connector Local implementation Worker }
binding SubmitRefund { connector Bank implementation Simulator }
```

## Worked example

This is a different service. It lends items to library members. The steps are
`refuse`, `wait` and `lend`, and the facts are:

```python
CASE = dict(overdue="Bool", loans="Int64", available="Bool")
```

```yodel
allow ChooseStep as s {
    require (s.name == "refuse" and (t.overdue or t.loans >= 3))
        or (s.name == "wait" and not (t.overdue or t.loans >= 3) and not t.available)
        or (s.name == "lend" and not (t.overdue or t.loans >= 3) and t.available)
}
```

The ticket says: *Members with overdue loans may now borrow books, but still not
equipment.* The limit of three loans is unchanged, so only the overdue rule gets
an exception. The policy needs a new fact:

```python
CASE = dict(overdue="Bool", loans="Int64", available="Bool", kind="Text")
```

```yodel
allow ChooseStep as s {
    require (s.name == "refuse"
            and ((t.overdue and t.kind != "book") or t.loans >= 3))
        or (s.name == "wait" and not t.available
            and not ((t.overdue and t.kind != "book") or t.loans >= 3))
        or (s.name == "lend" and t.available
            and not ((t.overdue and t.kind != "book") or t.loans >= 3))
}
```

Exactly one step must be allowed in every case, so change the condition in each
branch.

Test the new rule and the ones beside it: an overdue member borrows a book, an
overdue member is refused equipment, and an overdue member with three loans is
still refused a book.
