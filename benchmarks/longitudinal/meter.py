"""Measure and limit what model calls cost.

Every request gets a row in calls.jsonl as soon as it ends, including requests that
fail. The row keeps the usage the API reported, so costs can be recomputed.
"""

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

# Dollars per million tokens: input, 5-minute cache write, 1-hour cache write, cache
# read, output. Each entry applies up to a prompt length, which counts cached tokens.
# From https://platform.claude.com/docs/en/about-claude/pricing on PRICED.
PRICED = "2026-12-21"
PRICES = {
    "claude-sonnet-5-6": [(None, ("2", "2.50", "4", "0.10", "10"))],
    "claude-haiku-5-5": [
        (100_000, ("0.10", "0.125", "0.20", "0.01", "0.50")),
        (None, ("0.50", "0.625", "1", "0.05", "2.50")),
    ],
}
US_ONLY = Decimal("1.1")  # Multiplier when usage.inference_geo is "us".
KINDS = ("input", "write_5m", "write_1h", "read", "output")
ATTEMPTS = 4


class BudgetError(RuntimeError):
    """The next call might exceed the budget."""


class RequestError(RuntimeError):
    """The API rejected a request, so sending it again will not help."""


class Interrupted(RuntimeError):
    """A request failed on the way and can be sent again.

    `usage` is what the API had reported by then, or None if nothing had started.
    """

    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage


def tokens(usage):
    """Split a usage record into the kinds of token that have their own price."""
    written = usage.get("cache_creation_input_tokens") or 0
    split = usage.get("cache_creation") or {}
    hour = split.get("ephemeral_1h_input_tokens") or 0
    return dict(
        input=usage["input_tokens"],
        write_5m=written - hour,
        write_1h=hour,
        read=usage.get("cache_read_input_tokens") or 0,
        output=usage["output_tokens"],
    )


def rates(model, prompt):
    for limit, prices in PRICES[model]:
        if limit is None or prompt <= limit:
            return dict(zip(KINDS, map(Decimal, prices)))


def price(model, usage):
    """Exact cost of one request in dollars."""
    if usage.get("service_tier") not in (None, "standard"):
        raise ValueError(f"no price for tier {usage['service_tier']}")
    count = tokens(usage)
    rate = rates(model, sum(count.values()) - count["output"])
    total = sum(count[kind] * rate[kind] for kind in KINDS) / 1_000_000
    return total * US_ONLY if usage.get("inference_geo") == "us" else total


def ceiling(request):
    """A cautious limit on what a request can cost."""
    # Text and code run at three to four characters per token, so two is cautious.
    prompt = len(json.dumps(request)) // 2
    rate = rates(request["model"], prompt)
    dollars = prompt * rate["write_5m"] + request["max_tokens"] * rate["output"]
    return dollars / 1_000_000


def read(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


@dataclass
class Meter:
    """Send requests through a client, within a budget, and record each one."""

    path: Path
    client: object
    budget: Decimal | None = None
    pause: float = 5

    def __post_init__(self):
        self.lock = threading.Lock()
        # Earlier runs in this directory count toward the budget.
        self.spent = sum((Decimal(r["at_most"]) for r in read(self.path)), Decimal())
        self.reserved = Decimal()

    def call(self, request, **labels):
        """Return (message, row). Resend a request that was interrupted."""
        for attempt in range(1, ATTEMPTS + 1):
            message, row = self.once(request, dict(labels, attempt=attempt))
            if message:
                return message, row
            if attempt < ATTEMPTS:
                time.sleep(self.pause * attempt)
        raise Interrupted(row["error"])

    def once(self, request, labels):
        most = ceiling(request)
        with self.lock:
            if (
                self.budget is not None
                and self.spent + self.reserved + most > self.budget
            ):
                raise BudgetError(
                    f"${self.spent:.2f} of ${self.budget:.2f} is spent, and the next "
                    f"call could cost ${most:.2f}"
                )
            self.reserved += most
        start = time.monotonic()
        message, usage, fatal = None, None, None
        # If the process is stopped mid-request, assume the worst.
        error, started = "stopped", True
        try:
            message = self.client.send(request)
            usage, error = message["usage"], None
        except Interrupted as exc:
            usage, error, started = exc.usage, str(exc), exc.usage is not None
        except RequestError as exc:
            error, started, fatal = str(exc), False, exc
        finally:
            seconds = time.monotonic() - start
            row = dict(
                labels,
                time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                model=request["model"],
                served=message["model"] if message else None,
                id=message["id"] if message else None,
                stop=message["stop_reason"] if message else None,
                usage=usage,
                seconds=round(seconds, 3),
                error=error,
            )
            dollars, note = Decimal(), None
            if usage:
                try:
                    dollars = price(row["served"] or request["model"], usage)
                except (KeyError, ValueError) as exc:
                    note = f"unpriced: {exc}"
            # After a failure, the API may have billed output that never arrived.
            certain = not note and (message is not None or not started)
            at_most = dollars if certain else max(dollars, most)
            row.update(dollars=str(dollars), at_most=str(at_most), note=note)
            with self.lock:
                self.reserved -= most
                self.spent += at_most
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a") as file:
                    file.write(json.dumps(row) + "\n")
        if fatal:
            raise fatal
        if note:
            raise RequestError(note)
        if message and row["served"] != request["model"]:
            raise RequestError(f"{row['served']} answered for {request['model']}")
        return message, row


def total(rows):
    """Add up calls."""
    count = dict.fromkeys(KINDS, 0)
    for row in rows:
        if row["usage"]:
            for kind, n in tokens(row["usage"]).items():
                count[kind] += n
    return dict(
        calls=len(rows),
        failed=sum(r["error"] is not None for r in rows),
        tokens=count,
        dollars=str(sum((Decimal(r["dollars"]) for r in rows), Decimal())),
        at_most=str(sum((Decimal(r["at_most"]) for r in rows), Decimal())),
        api_seconds=round(sum(r["seconds"] for r in rows), 3),
    )


class Live:
    """The Anthropic API. Every call costs money."""

    simulated = False

    def __init__(self, **options):
        import anthropic

        self.api = anthropic
        # The SDK resends requests that failed before a reply started.
        self.client = anthropic.Anthropic(**{"max_retries": 5, **options})

    def send(self, request):
        api, usage = self.api, None
        try:
            with self.client.messages.stream(**request) as stream:
                for event in stream:
                    if event.type == "message_start":
                        usage = event.message.usage.to_dict()
                    elif event.type == "message_delta":
                        seen = event.usage.to_dict()
                        usage.update({k: v for k, v in seen.items() if v is not None})
                message = stream.get_final_message().to_dict()
            # A connection that closes early can look like a complete reply.
            if not message.get("stop_reason"):
                raise Interrupted("the reply was cut off", usage)
            return message
        except Interrupted:
            raise
        except api.APIStatusError as exc:
            code = exc.status_code
            if 400 <= code < 500 and code not in (408, 409, 429):
                raise RequestError(f"{code}: {exc.message}") from exc
            raise Interrupted(f"{code}: {exc.message}", usage) from exc
        except Exception as exc:
            # The connection can drop in several libraries once a reply has started.
            raise Interrupted(f"{type(exc).__name__}: {exc}", usage) from exc
