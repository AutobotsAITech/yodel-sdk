# Working on this service

| File | Contents |
|---|---|
| `refund.py` | The refund rules, and `decide(view)` |
| `test_refund.py` | Tests. They call `decide(view)` directly |
| `docs/interface.md` | The view, the commands and the field definitions |

Business rules belong in `refund.py`. You may edit it and the tests, and add
files. Only the standard library is available at run time.

## Checks

```sh
pytest -q                       # run the tests
mypy refund.py                  # check types
diff -ru /start /work           # what you changed in this session
```

## Conventions

- `decide` receives plain data and returns plain data. It keeps no state.
- Amounts are integers, in cents. Times are integers, in minutes.
- Put limits in named constants at the top of the file.
- Give each rule its own small function, so that a change touches one place.

## Worked example

This is a different service. It lends items to library members.

```python
MAX_LOANS = 3


def blocked(member):
    return member["overdue"] or member["loans"] >= MAX_LOANS


def decide(view):
    if blocked(view["member"]):
        return {"do": "refuse"}
    if not view["item"]["available"]:
        return {"do": "wait"}
    return {"do": "lend"}
```

The ticket says: *Members with overdue loans may now borrow books, but still not
equipment.* The limit of three loans is unchanged, so only the overdue rule gets
an exception.

```python
MAX_LOANS = 3


def blocked(member, item):
    overdue = member["overdue"] and item["kind"] != "book"
    return overdue or member["loans"] >= MAX_LOANS


def decide(view):
    if blocked(view["member"], view["item"]):
        return {"do": "refuse"}
    if not view["item"]["available"]:
        return {"do": "wait"}
    return {"do": "lend"}
```

Test the new rule and the ones beside it: an overdue member borrows a book, an
overdue member is refused equipment, and an overdue member with three loans is
still refused a book.
