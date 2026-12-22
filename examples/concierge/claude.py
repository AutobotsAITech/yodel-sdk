"""Ask a Claude model for one structured reply. Needs ANTHROPIC_API_KEY."""

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from yodel import Data

URL = "https://api.anthropic.com/v1/messages"
MODEL = "claude-haiku-4-5-20251001"
BUSY = (429, 500, 502, 503, 529)


def post(body: Data) -> Data:
    request = urllib.request.Request(
        URL,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
        },
    )
    for wait in (2, 4, None):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                found: Data = json.load(response)
                return found
        except urllib.error.HTTPError as e:
            if e.code in BUSY and wait:
                time.sleep(wait)
                continue
            try:
                why = json.load(e)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                why = e.reason
            raise OSError(f"The model couldn't be reached ({e.code}). {why}") from e
        except urllib.error.URLError as e:
            raise OSError(f"The model couldn't be reached. {e.reason}") from e
    raise AssertionError


def asker(
    model: str = MODEL, send: Callable[[Data], Data] = post
) -> Callable[[str, Data, Data], Any]:
    def ask(instructions: str, given: Data, schema: Data) -> Any:
        """The reply's data, or None if the model didn't use the tool once."""
        answer = send(
            dict(
                model=model,
                max_tokens=4096,
                system=instructions + "\nAlways answer by calling the reply tool.",
                messages=[dict(role="user", content=json.dumps(given))],
                tools=[
                    dict(name="reply", description="Your answer.", input_schema=schema)
                ],
                # Some models refuse a forced tool.
                tool_choice=dict(type="auto", disable_parallel_tool_use=True),
            )
        )
        calls = [c["input"] for c in answer["content"] if c["type"] == "tool_use"]
        return calls[0] if len(calls) == 1 else None

    return ask
