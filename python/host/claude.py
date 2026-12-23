"""Send one request to a Claude model and stream its answer. It never retries.

A retry inside an adapter would hide an attempt that may have run and been charged for.
Only an answer that arrived whole, with its usage, is returned. A clear refusal raises
`NotRun`, and everything else is left to mean that nobody knows.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
import json
import socket
from time import monotonic
from typing import Any
from yodel import Data, canonical, decode
from yodel.models import Answer, Model, NotRun, Request, Usage, Watch

HOST = "api.anthropic.com"
# The API turned the request away before running it. A 500, 502, 503 or 504 may come
# after the model has started, so it isn't one of these.
TURNED_AWAY = {400, 401, 403, 404, 413, 429, 529}
# Tokens the API adds for the system prompt that explains tools.
OVERHEAD = 2048
LIMIT = 4_194_304


@dataclass(frozen=True)
class Claude:
    """`key` is the API key. It is left out of the representation and every request
    digest, and only this adapter ever holds it."""

    key: str = field(repr=False)
    connect: Callable[[float], HTTPConnection] = field(
        default=lambda seconds: HTTPSConnection(HOST, timeout=seconds), repr=False
    )

    def body(self, model: Model, request: Request, tokens: int) -> bytes:
        given = dict(
            context=request.context,
            view=request.view,
            evidence=request.evidence,
            problems=request.problems,
        )
        return canonical(
            dict(
                model.options,
                model=model.id,
                max_tokens=tokens,
                stream=True,
                system=request.instructions
                + "\nAnswer by calling the reply tool once.",
                messages=[
                    dict(role="user", content=json.dumps(given, ensure_ascii=False))
                ],
                tools=[
                    dict(
                        name="reply",
                        description="Your answer.",
                        # The API refuses a choice at the top of a tool's schema.
                        input_schema=dict(
                            type="object",
                            properties=dict(reply=request.schema),
                            required=["reply"],
                            additionalProperties=False,
                        ),
                    )
                ],
                # Some models refuse a forced tool.
                tool_choice=dict(type="auto", disable_parallel_tool_use=True),
            )
        )

    def bound(self, model: Model, request: Request) -> int:
        # A token is at least one byte.
        return len(self.body(model, request, request.tokens)) + OVERHEAD

    def send(self, model: Model, request: Request, watch: Watch) -> Answer:
        start = monotonic()
        body = self.body(model, request, request.tokens - self.bound(model, request))
        connection = self.connect(request.seconds)
        try:
            try:
                connection.connect()
            except OSError as e:
                raise NotRun("CONNECT") from e
            # The response may drop the connection's own reference to the socket.
            wire: socket.socket = connection.sock

            def left() -> None:
                rest = request.seconds - (monotonic() - start)
                if rest <= 0:
                    raise TimeoutError
                wire.settimeout(rest)

            left()
            connection.request(
                "POST",
                "/v1/messages",
                body,
                {
                    "Content-Type": "application/json",
                    "x-api-key": self.key,
                    "anthropic-version": "2023-06-01",
                },
            )
            response = connection.getresponse()
            if response.status in TURNED_AWAY:
                raise NotRun(f"HTTP {response.status}")
            if response.status != 200:
                raise ConnectionError(f"HTTP {response.status}")
            reply, usage, name, reason = gather(events(response, left), watch)
        finally:
            connection.close()
        return Answer(reply, usage, name, monotonic() - start, reason)


def events(response: HTTPResponse, left: Callable[[], None]) -> Iterator[Data]:
    size = 0
    while True:
        left()
        line = response.readline(LIMIT)
        size += len(line)
        if not line:
            return
        if size > LIMIT:
            raise ConnectionError("SIZE")
        if line.startswith(b"data:"):
            event: Data = json.loads(line[5:])
            yield event


def count(tokens: Any) -> int:
    """One counter as it was sent. Adding them up first could hide a malformed one."""
    if type(tokens) is not int or tokens < 0:
        raise ValueError("USAGE")
    return tokens


def gather(stream: Iterator[Data], watch: Watch) -> tuple[Any, Usage, str, str]:
    """Put an answer together. It counts only if the stream says that it ended."""
    name, reason, spent, sent = "", "", -1, -1
    calls: dict[int, list[str]] = {}
    for event in stream:
        kind = event["type"]
        if kind == "message_start":
            usage = event["message"]["usage"]
            name = event["message"]["model"]
            spent = count(usage["input_tokens"])
            for part in ("cache_creation_input_tokens", "cache_read_input_tokens"):
                # The API may leave these out or send null.
                if usage.get(part) is not None:
                    spent += count(usage[part])
        elif kind == "content_block_start":
            if event["content_block"]["type"] == "tool_use":
                calls[event["index"]] = []
        elif kind == "content_block_delta":
            text = event["delta"].get("partial_json")
            if text and event["index"] in calls:
                calls[event["index"]].append(text)
                watch(dict(event="text", text=text))
        elif kind == "message_delta":
            reason = event["delta"].get("stop_reason") or reason
            # This is the total so far, not an addition.
            sent = count(event["usage"]["output_tokens"])
        elif kind == "message_stop":
            # `Usage` refuses a count that never came.
            total = Usage(spent, sent)
            if reason == "max_tokens":
                return None, total, name, "TRUNCATED"
            if len(calls) != 1:
                return None, total, name, "NO_REPLY"
            try:
                found = decode("".join(next(iter(calls.values()))).encode())
                return found["reply"], total, name, ""
            except (ValueError, KeyError, TypeError):
                return None, total, name, "NOT_JSON"
        elif kind == "error":
            raise ConnectionError("STREAM")
    raise ConnectionError("CUT_OFF")
