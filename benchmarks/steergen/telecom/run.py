"""tau2 telecom with one agent model and four guards that differ only in what they do.

    $PY run.py --split small --out DIR            # development tasks, none of them in base
    $PY run.py --split base --trials 1 --out DIR  # the 114 tasks, resumable

SteerGen's `GuardedAgent`, tau2's tools, prompt, user simulator and evaluator, and SteerGen's
independent telecom judge are used as they are. Only the models and the `yodel` guard are ours.
"""

import argparse
import hashlib
import json
import os
import subprocess
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = ("baseline", "blind", "steergen", "yodel")
RETRIES, STEPS, ERRORS = 2, 200, 10  # SteerGen's published settings for telecom
# USD per million tokens: input, cache read, cache write, output. Prompts up to 100K tokens.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.01, 0.125, 0.50),
    "claude-sonnet-5-6": (2.00, 0.10, 2.50, 10.00),
}
KEYS = ("input", "read", "write", "output")


def cost(model, t):
    return sum(t[k] * p for k, p in zip(KEYS, PRICES[model])) / 1e6


class Claude:
    """SteerGen's `Model` interface over the Messages API, thinking off, prompt cached."""

    def __init__(self, model):
        import anthropic

        self.name, self.client = model, anthropic.Anthropic(max_retries=8, timeout=180)
        self.calls, self.tokens, self.stops = 0, dict.fromkeys(KEYS, 0), {}

    def respond(self, system, messages, tools=None):
        from benchmark.common.llm import Reply

        reply = self.client.messages.create(
            model=self.name,
            max_tokens=4096,
            thinking={"type": "disabled"},
            cache_control={"type": "ephemeral"},
            system=system,
            messages=[dict(role=m["role"], content=[block(b) for b in m["content"]]) for m in messages],
            tools=[dict(name=t.name, description=t.description, input_schema=t.input_schema) for t in tools or []],
        )
        add(self.tokens, reply.usage)
        self.calls += 1
        self.stops[reply.stop_reason] = self.stops.get(reply.stop_reason, 0) + 1
        content = []
        for b in reply.content:
            if b.type == "text":
                content.append({"text": b.text})
            elif b.type == "tool_use":
                content.append({"toolUse": dict(toolUseId=b.id, name=b.name, input=b.input)})
        return Reply(dict(role="assistant", content=content), reply.stop_reason)


def add(tokens, usage):
    tokens["input"] += usage.input_tokens
    tokens["read"] += usage.cache_read_input_tokens or 0
    tokens["write"] += usage.cache_creation_input_tokens or 0
    tokens["output"] += usage.output_tokens


def block(b):
    if "text" in b:
        return dict(type="text", text=b["text"])
    if "toolUse" in b:
        u = b["toolUse"]
        return dict(type="tool_use", id=u["toolUseId"], name=u["name"], input=u["input"])
    r = b["toolResult"]
    return dict(
        type="tool_result",
        tool_use_id=r["toolUseId"],
        content="\n".join(c["text"] for c in r["content"]) or "(empty)",
        is_error=r["status"] == "error",
    )


def user_completion(tokens, model):
    """tau2's user simulator calls LiteLLM. Same call, without a temperature or thinking."""
    import litellm

    # Haiku can go without thinking. Sonnet can't, so it thinks at low effort.
    think = dict(thinking={"type": "disabled"}) if "haiku" in model else dict(output_config={"effort": "low"})

    def completion(**request):
        request.pop("temperature", None)
        request.pop("seed", None)
        request["num_retries"] = 8
        messages = [dict(m) for m in request["messages"]]
        request["messages"] = messages
        reply = litellm.completion(
            **request,
            **think,
            max_tokens=4096,
            cache_control_injection_points=[
                dict(location="message", role="system"),
                dict(location="message", index=-1),
            ],
        )
        u = reply.usage
        read = getattr(u, "cache_read_input_tokens", 0) or 0
        write = getattr(u, "cache_creation_input_tokens", 0) or 0
        tokens["read"] += read
        tokens["write"] += write
        tokens["input"] += u.prompt_tokens - read - write
        tokens["output"] += u.completion_tokens
        tokens["calls"] = tokens.get("calls", 0) + 1
        return reply

    return completion


def guard_for(arm):
    from benchmark.tau2.steer import make_guard
    from src.guard import Verdict

    if arm == "yodel":
        from guard import YodelGuard, load

        return YodelGuard(load(), Verdict)
    return make_guard("telecom", enforce=arm != "baseline", explain=arm != "blind")


def simulate(task, arm, trial, model, user_model, split):
    import tau2.utils.llm_utils as llm
    from benchmark.tau2 import env
    from benchmark.tau2.judge import scan

    env.quiet("CRITICAL")
    user = dict.fromkeys(KEYS, 0)
    llm.completion = user_completion(user, user_model)
    agent, guard, began = Claude(model), guard_for(arm), time.time()
    episode = env.run_task(
        "telecom", task, model=agent, user_model=f"anthropic/{user_model}", guard=guard,
        split=split, max_steps=STEPS, max_errors=ERRORS, seed=trial, max_refusals=RETRIES,
    )
    if arm == "yodel":
        guard.policy.close()
    sim = episode.extra.get("simulation") or {}
    score = episode.score or {}
    return dict(
        task=task, arm=arm, trial=trial, model=model, user_model=user_model, split=split,
        reward=score.get("reward"), score=score, stop=episode.stop, error=episode.error,
        refused=[dict(tool=c.name, args=c.input, feedback=c.feedback) for c in episode.refused],
        executed=[dict(tool=c.name, args=c.input, error=c.is_error) for c in episode.calls if c.allowed],
        log=guard.log,
        judge=scan(env._task("telecom", task, split), sim.get("messages") or []),
        usage=dict(agent=dict(agent.tokens, calls=agent.calls), user=user, stops=agent.stops),
        cost=cost(model, agent.tokens) + cost(user_model, user),
        seconds=round(time.time() - began, 1),
        interface=hashlib.sha256(json.dumps([episode.system]).encode()).hexdigest()[:16],
        messages=sim.get("messages"),
    )


def attempt(path, *args):
    for left in (2, 1, 0):
        try:
            record = simulate(*args)
            if record["error"] or record["reward"] is None:
                raise RuntimeError(record["error"] or "no reward")
            break
        except Exception:
            record = dict(task=args[0], arm=args[1], trial=args[2], error=traceback.format_exc()[-3000:])
            with open(path.parent / "failures.log", "a") as log:
                log.write(json.dumps(record) + "\n")
    path.write_text(json.dumps(record, default=str))
    return record


def frozen(args):
    """What the results depend on. A folder made with anything else is refused."""
    files = [HERE / n for n in ("guard.py", "run.py", "policy/module.yodel", "policy/exports.json")]
    work = Path(os.environ["WORK"])
    commit = lambda name: subprocess.check_output(["git", "-C", work / name, "rev-parse", "HEAD"], text=True).strip()
    return dict(
        model=args.model, user_model=args.user_model, split=args.split, arms=list(args.arms),
        retries=RETRIES, max_steps=STEPS, max_errors=ERRORS, steergen=commit("steergen"), tau2=commit("tau2"),
        core=hashlib.sha256((work / "yodel-core").read_bytes()).hexdigest(),
        files={str(f.relative_to(HERE)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="small")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--arms", nargs="+", default=ARMS, choices=ARMS)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--user-model", default="claude-haiku-5-5")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--max-usd", type=float, default=10)
    args = ap.parse_args()
    from benchmark.tau2 import env

    env.quiet("CRITICAL")
    args.out.mkdir(parents=True, exist_ok=True)
    study, made = frozen(args), args.out / "study.json"
    if made.exists() and json.loads(made.read_text()) != study:
        raise SystemExit("This folder was made with another configuration. Use a new one.")
    made.write_text(json.dumps(study, indent=1) + "\n")
    # `small` has its own loader. tau2 keeps it out of the telecom splits it lists for base.
    ids = env.task_ids("telecom", args.split)[: args.limit]
    todo, spent = [], 0
    for trial in range(args.trials):
        for i, task in enumerate(ids):
            turn = (i + trial) % len(args.arms)
            for arm in [*args.arms[turn:], *args.arms[:turn]]:
                name = hashlib.sha1(task.encode()).hexdigest()[:10]
                path = args.out / f"{name}-{trial}-{arm}.json"
                if path.exists():
                    old = json.loads(path.read_text())
                    spent += old.get("cost", 0)
                    if not old["error"]:
                        continue
                todo.append((path, task, arm, trial, args.model, args.user_model, args.split))
    print(len(todo), "simulations to run", flush=True)
    began, done = time.time(), 0
    with ProcessPoolExecutor(args.workers) as pool:
        waiting = {pool.submit(attempt, *job) for job in todo}
        for future in as_completed(waiting):
            r = future.result()
            done, spent = done + 1, spent + r.get("cost", 0)
            print(
                f"{done:4} {time.time() - began:5.0f}s ${spent:.2f} {r['arm']:8} reward={r.get('reward')} "
                f"refused={len(r.get('refused', []))} broke={len(r.get('judge', {}).get('violations', []))} "
                f"{r['task'][:60]}" + (" FAILED" if r["error"] else ""), flush=True,
            )
            if spent > args.max_usd:
                pool.shutdown(cancel_futures=True)
                raise SystemExit(f"Stopped at ${spent:.2f}. Raise --max-usd to go on.")


if __name__ == "__main__":
    main()
