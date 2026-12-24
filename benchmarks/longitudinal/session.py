"""One coding-agent session: a model, a container and a limited number of turns."""

import json
import time

from .repo import docs
from .sandbox import COMMAND_SECONDS, Sandbox, SandboxError

TURNS = 40  # Model replies per session. The same in both arms.
TOKENS = 250_000  # Output tokens per session.
REPLY = 128_000  # Output tokens per reply, the most the models allow.
EFFORT = "medium"
WARN = 5
ROUNDS = 3  # Times a correction session sees its remaining failures.

RULES = {"python": "refund.py", "yodel": "refund.yodel"}
SYSTEM = """\
You maintain a small refund service. Its repository is in /work, and you work on it \
with the tools provided. Read docs/guide.md and docs/interface.md first.

Do what the message asks and nothing more. Everything it does not mention must keep \
working as it does now. Business rules belong in {rules}. Add or update tests for \
what you change, and run the checks in docs/guide.md before you finish.

Nobody can answer questions, so make reasonable decisions yourself. You have {turns} \
turns, and one turn can make several tool calls. When the work is done, reply with a \
one-paragraph summary and no tool call."""

TOOLS = [
    dict(
        name="bash",
        description="Run a shell command in /work and return its output and exit code. "
        "Each call starts a new shell. There is no network. A command is stopped "
        f"after {COMMAND_SECONDS} seconds.",
        input_schema=dict(
            type="object",
            properties=dict(command=dict(type="string")),
            required=["command"],
        ),
    ),
    dict(
        name="write_file",
        description="Create a file, or replace all of its contents. A relative path "
        "starts at /work.",
        input_schema=dict(
            type="object",
            properties=dict(path=dict(type="string"), content=dict(type="string")),
            required=["path", "content"],
        ),
    ),
    dict(
        name="edit_file",
        description="Replace one piece of text in a file. `old` must match exactly "
        "and appear exactly once.",
        input_schema=dict(
            type="object",
            properties=dict(
                path=dict(type="string"),
                old=dict(type="string"),
                new=dict(type="string"),
            ),
            required=["path", "old", "new"],
        ),
    ),
]
INPUTS = {tool["name"]: tool["input_schema"]["required"] for tool in TOOLS}


def use(box, name, data):
    """Run one tool call. Return (text, is_error, exit code)."""
    wanted = INPUTS.get(name)
    if wanted is None:
        return f"there is no tool named {name}", True, None
    if not all(isinstance(data.get(key), str) for key in wanted):
        return f"{name} needs text for: {', '.join(wanted)}", True, None
    try:
        if name == "bash":
            output, code = box.bash(data["command"])
            return f"{output}\n(exit code {code})".lstrip("\n"), False, code
        if name == "write_file":
            box.write(data["path"], data["content"])
            return "written", False, None
        text = box.read(data["path"])
        if not data["old"] or text.count(data["old"]) != 1:
            count = text.count(data["old"]) if data["old"] else 0
            return f"`old` appears {count} times, not once", True, None
        box.write(data["path"], text.replace(data["old"], data["new"]))
        return "edited", False, None
    except (SandboxError, ValueError) as exc:
        # A missing file or a null byte is the agent's mistake. A dead container is not.
        if not box.alive():
            raise
        return str(exc).strip(), True, None


def run(meter, model, arm, revision, files, message, folder, labels, again=None):
    """Run a session. Return (files, record).

    `again(files)` is called whenever the agent finishes. It returns another message
    to continue with, or None. Correction sessions use it to reveal failures.
    """
    folder.mkdir(parents=True, exist_ok=True)
    transcript = (folder / "transcript.jsonl").open("x")

    def note(**entry):
        transcript.write(json.dumps(entry) + "\n")
        transcript.flush()

    request = dict(
        model=model,
        max_tokens=REPLY,
        system=SYSTEM.format(rules=RULES[arm], turns=TURNS),
        tools=TOOLS,
        thinking=dict(type="adaptive", display="summarized"),
        output_config=dict(effort=EFFORT),
        cache_control=dict(type="ephemeral"),
    )
    note(request=request)
    messages = [dict(role="user", content=message)]
    note(message=messages[0])
    start = time.monotonic()
    calls, commands, output, turns, end = [], [], 0, 0, None
    with transcript, Sandbox(arm, {**files, **docs(arm, revision)}) as box:
        while end is None:
            reply, row = meter.call(dict(request, messages=messages), **labels)
            calls.append(row["id"])
            output += row["usage"]["output_tokens"]
            turns += 1
            messages.append(dict(role="assistant", content=reply["content"]))
            note(reply=reply)
            if reply["stop_reason"] == "end_turn":
                files, ignored = box.files()
                more = again(files) if again else None
                if more is None:
                    end = "finished"
                    break
                content = [dict(type="text", text=more)]
            elif reply["stop_reason"] == "tool_use":
                content = []
                for block in reply["content"]:
                    if block["type"] != "tool_use":
                        continue
                    began = time.monotonic()
                    text, wrong, code = use(box, block["name"], block["input"])
                    commands.append(
                        dict(
                            turn=turns,
                            tool=block["name"],
                            command=block["input"].get("command"),
                            exit=code,
                            error=wrong,
                            seconds=round(time.monotonic() - began, 3),
                        )
                    )
                    content.append(
                        dict(
                            type="tool_result",
                            tool_use_id=block["id"],
                            content=text,
                            is_error=wrong,
                        )
                    )
            else:
                # max_tokens or refusal. A cut-off reply can hold half a tool call.
                end = reply["stop_reason"]
                break
            if turns >= TURNS:
                end = "turns"
            elif output >= TOKENS:
                end = "tokens"
            elif TURNS - turns == WARN:
                content.append(dict(type="text", text=f"You have {WARN} turns left."))
            messages.append(dict(role="user", content=content))
            note(message=messages[-1])
        files, ignored = box.files()
    return files, dict(
        end=end,
        turns=turns,
        commands=commands,
        ignored=ignored,
        tool_seconds=round(sum(c["seconds"] for c in commands), 3),
        seconds=round(time.monotonic() - start, 3),
        call_ids=calls,
    )
