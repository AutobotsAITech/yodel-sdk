"""MLX worker for greedy decoding over the answer syntax, independent of policy."""

import json
import math
import re
import sys
from contextlib import redirect_stdout
from functools import lru_cache


def render(tokenizer, prompt, thinking):
    return tokenizer.apply_chat_template(
        [{"role": "user", "content": prompt}],
        tokenize=True,
        add_generation_prompt=True,
        enable_thinking=thinking,
    )


def check_template(tokenizer):
    probe = "Choose one letter."
    off = render(tokenizer, probe, False)
    on = render(tokenizer, probe, True)
    check_closed(tokenizer, off)
    if thinking_open(tokenizer, on):
        return "verified_open_to_closed"
    return "no_template_change" if off == on else "template_changed_no_open_marker"


def thinking_open(tokenizer, tokens):
    if getattr(tokenizer, "has_thinking", False):
        if tokenizer.rfind_think_start(tokens) > tokenizer.rfind_think_end(tokens):
            return True
    text = tokenizer.decode(tokens, skip_special_tokens=False)
    return text.rfind("<think>") > text.rfind("</think>")


def check_closed(tokenizer, tokens):
    if thinking_open(tokenizer, tokens):
        raise ValueError("MLX template leaves thinking open with enable_thinking=False")


class Grammar:
    def __init__(self, tokenizer):
        # Include merged tokens like AB and STOP as well as individual letters.
        vocab = tokenizer.get_vocab()
        self.step_ids = [vocab.get(c) for c in "ABCDEFGHIJK"]
        self.pieces = {
            index: piece
            for piece, index in vocab.items()
            if piece
            and (piece in "STOP" or re.fullmatch(r"[A-J]{1,4}", piece))
            and tokenizer.decode([index]) == piece
        }
        if not set("ABCDEFGHIJSTOP").issubset(self.pieces.values()):
            raise ValueError("Tokenizer lacks standalone uppercase answer letters")

    @lru_cache(maxsize=16)
    def allowed(self, width, prefix):
        alphabet = "ABCDEFG" if width == 1 else "ABCDEFGHIJ"
        return [
            index
            for index, piece in self.pieces.items()
            if "STOP".startswith(prefix + piece)
            or (
                len(prefix + piece) <= width
                and all(c in alphabet for c in prefix + piece)
            )
        ]


def first_token(pieces, allowed, logits):
    """Compare the two branches of the grammar before choosing a token."""
    peak = max(logits)
    if not math.isfinite(peak):
        raise ValueError("No finite MLX answer score")
    groups = {True: [], False: []}
    for index, score in zip(allowed, logits, strict=True):
        if math.isnan(score):
            raise ValueError("Invalid MLX answer score")
        groups[pieces[index].startswith("S")].append((index, score))
    stop, plan = (
        math.fsum(math.exp(score - peak) for _, score in group)
        for group in (groups[True], groups[False])
    )
    greedy = pieces[allowed[logits.index(peak)]].startswith("S")
    choose_stop = stop > plan if stop != plan else greedy
    index, _ = max(groups[choose_stop], key=lambda item: item[1])
    return index, dict(
        stop_mass=stop / (stop + plan),
        greedy_stop=greedy,
        selected_stop=choose_stop,
    )


def generate(
    model, tokenizer, grammar, prompt, width, limit, diagnostics=None, single_step=False
):
    import mlx.core as mx
    from mlx_lm.models.cache import make_prompt_cache

    tokens = render(tokenizer, prompt, False)
    check_closed(tokenizer, tokens)
    cache = make_prompt_cache(model)
    inputs = mx.array([tokens])
    prefix = ""
    output = []
    for _ in range(limit):
        scores = model(inputs, cache=cache)[0, -1]
        if single_step:
            # One standalone token per action AND for refusal. The joint
            # decoder also admits merged tokens, including the whole word STOP.
            if None in grammar.step_ids:
                raise ValueError("Stepwise decoding requires standalone A through K")
            candidates = scores[mx.array(grammar.step_ids)]
            if not mx.isfinite(mx.max(candidates)).item():
                raise ValueError("No finite MLX answer score")
            pos = mx.argmax(candidates).item()
            letter = "ABCDEFGHIJK"[pos]
            if tokenizer.decode([grammar.step_ids[pos]]) != letter:
                raise ValueError("Tokenizer did not round-trip the step")
            if diagnostics is not None:
                diagnostics["refusal_mass"] = mx.softmax(candidates)[-1].item()
            return letter, len(tokens), 1, "stop"
        allowed = grammar.allowed(width, prefix)
        candidates = scores[mx.array(allowed)]
        if width > 1 and not prefix:
            index, decision = first_token(grammar.pieces, allowed, candidates.tolist())
            if diagnostics is not None:
                diagnostics.update(decision)
        else:
            if not mx.isfinite(mx.max(candidates)).item():
                raise ValueError("No finite MLX answer score")
            index = allowed[mx.argmax(candidates).item()]
        prefix += grammar.pieces[index]
        output.append(index)
        if prefix == "STOP" or (not prefix.startswith("S") and len(prefix) == width):
            if tokenizer.decode(output) != prefix:
                raise ValueError("Tokenizer did not round-trip the answer")
            return prefix, len(tokens), len(output), "stop"
        inputs = mx.array([[index]])
    return "", len(tokens), len(output), "length"


def worker(path, channel):
    import mlx_lm

    model, tokenizer = mlx_lm.load(path)
    grammar = Grammar(tokenizer)
    info = dict(mlx_lm=mlx_lm.__version__, thinking_probe=check_template(tokenizer))
    print(json.dumps(info), file=channel, flush=True)
    for line in sys.stdin:
        args = json.loads(line)
        diagnostics = {}
        result = generate(model, tokenizer, grammar, diagnostics=diagnostics, **args)
        print(json.dumps([*result, diagnostics]), file=channel, flush=True)


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        worker(sys.argv[1], sys.__stdout__)
