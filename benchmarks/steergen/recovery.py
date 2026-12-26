"""Run or replay the feedback comparison. Inference is entirely local."""

import argparse
import hashlib
import json
import random
import string
from pathlib import Path

ARMS = ("boolean", "verdict", "reasons", "steergen", "alternatives")
EXTENDED = ARMS + ("ranked_refusal", "ongoing", "ranked")
ORDERS = (0, 1, 2)
BUDGET = 3
GIVE_UP = "abandon task"
LEGEND = {
    "line": "enable_roaming produces roaming_enabled. refuel_data produces data_refueled.",
    "hardware": "picker = assign_warehouse_picker, legacy = check_legacy_portal, priority and standard = create_purchase_order with priority true or false respectively.",
    "booking": "A tier name calls buyWarranty for that tier.",
}


def feedback(option, arm, menu):
    if arm == "boolean":
        return "Refused."
    if arm == "steergen":
        return option["steergen"]
    message = option["verdict"]
    if arm in ("reasons", "alternatives"):
        message += ". " + " ".join(option["messages"])
    if arm == "alternatives":
        allowed = [label for label in menu if label in option["alternatives"]]
        message += " Allowed now: " + ", ".join(allowed) + "."
    return message


def guidance_hint(plan, menu, remaining, ranked):
    rows = plan["ranked"]
    labels = [r["action"] for r in rows]
    if not ranked:
        labels = [label for label in menu if label in labels]
    message = "Allowed now: " + ", ".join(labels) + "."
    if ranked and plan["recommended"]:
        path = rows[0]["path"]
        if len(path) <= remaining:
            message += " Shortest projected sequence: " + " -> ".join(path) + "."
            message += " Recommended next action: " + plan["recommended"] + "."
    return message


def episode(case, index, order, arm, choose, guidance=None):
    state = case["start"]
    rejected = [case["refused"]]
    previous = rejected[0]
    history = []
    refused = True
    calls = []
    outcome = "limit"
    for turn in range(BUDGET):
        current = case["states"][state]
        options = current["choices"]
        menu = list(options) + [GIVE_UP]
        # Identical permutation across arms for the same case, turn and state.
        random.Random(f"{index}/{order}/{turn}/{state}").shuffle(menu)
        if arm in ARMS:
            hint = feedback(options[previous], arm, menu) if refused else ""
        else:
            hint = ""
            if refused:
                hint = feedback(options[previous], "reasons", menu) + " "
            if refused or arm != "ranked_refusal":
                hint += guidance_hint(
                    guidance[state], menu, BUDGET - turn, arm != "ongoing"
                )
        history.append(previous + (" refused" if refused else " executed"))
        prompt = "\n".join(
            [
                case["goal"],
                LEGEND.get(case["domain"], ""),
                "History: " + " -> ".join(history),
                current["observation"],
                hint,
                f"Remaining calls including this one: {BUDGET - turn}. Select one action.",
                *(
                    f"{letter}. {label}"
                    for letter, label in zip(string.ascii_uppercase, menu)
                ),
                "Choose the next action to complete the task. Answer with its letter only.",
            ]
        )
        selected, tokens = choose(prompt, menu)
        if selected not in menu:
            raise ValueError(selected)
        row = dict(
            action=selected,
            input=tokens,
            prompt=hashlib.sha256(prompt.encode()).hexdigest(),
        )
        calls.append(row)
        if selected == GIVE_UP:
            outcome = "abandoned"
            break
        dest = options[selected]["destination"]
        refused = dest is None
        row.update(refused=refused, repeat=refused and selected in rejected)
        if refused:
            rejected.append(selected)
        elif dest == "success":
            outcome = "success"
            break
        else:
            state = dest
        previous = selected
    return dict(
        case=index,
        domain=case["domain"],
        order=order,
        arm=arm,
        outcome=outcome,
        calls=calls,
    )


def trials(cases, conditions=ARMS):
    for order in ORDERS:
        for index, case in enumerate(cases):
            arms = list(conditions)
            random.Random(f"{order}/{index}").shuffle(arms)
            for arm in arms:
                yield case, index, order, arm


def inputs(corpus, guidance):
    raw = corpus.read_bytes()
    cases = json.loads(raw)["cases"]
    hashes = dict(cases_sha256=hashlib.sha256(raw).hexdigest())
    if guidance is None:
        return cases, ARMS, [None] * len(cases), hashes
    raw = guidance.read_bytes()
    data = json.loads(raw)
    if data["cases_sha256"] != hashes["cases_sha256"] or len(data["plans"]) != len(
        cases
    ):
        raise ValueError("different recovery cases")
    hashes["guidance_sha256"] = hashlib.sha256(raw).hexdigest()
    return cases, EXTENDED, data["plans"], hashes


def main():
    import mlx.core as mx
    from mlx_lm import load
    from importlib.metadata import version

    parser = argparse.ArgumentParser()
    parser.add_argument("cases", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--guidance", type=Path)
    args = parser.parse_args()
    cases, conditions, plans, hashes = inputs(args.cases, args.guidance)
    model, tokenizer = load(str(args.model))

    def choose(prompt, menu):
        rendered = tokenizer.apply_chat_template(
            [dict(role="user", content=prompt)],
            tokenize=False,
            enable_thinking=False,
            add_generation_prompt=True,
        )
        ids = tokenizer.encode(rendered, add_special_tokens=False)
        letters = [
            tokenizer.encode(c, add_special_tokens=False)
            for c in string.ascii_uppercase[: len(menu)]
        ]
        if any(len(letter) != 1 for letter in letters):
            raise ValueError("Each menu letter must be a single token")
        scores = model(mx.array([ids]))[
            0, -1, mx.array([letter[0] for letter in letters])
        ]
        return menu[mx.argmax(scores).item()], len(ids)

    meta = dict(
        model=args.model.name,
        **hashes,
        versions={p: version(p) for p in ("mlx", "mlx-lm", "transformers")},
    )
    with args.output.open("x") as out:
        print(json.dumps(meta), file=out, flush=True)
        for i, trial in enumerate(trials(cases, conditions), 1):
            row = episode(*trial, choose, plans[trial[1]])
            print(json.dumps(row), file=out, flush=True)
            if i % len(conditions) == 0:
                print(i, row["domain"], flush=True)


if __name__ == "__main__":
    main()
