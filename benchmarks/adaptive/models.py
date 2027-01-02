"""Stateless model adapters. No tool access or automatic retries of ambiguous calls."""

import json
import os
import re
import ssl
import sys
import time
from pathlib import Path
from .multi import PREFIX, step_prompt
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)
from urllib.error import HTTPError, URLError

API = "https://api.anthropic.com/v1/"
MACOS_CA = Path("/etc/ssl/cert.pem")


class NotSent(RuntimeError):
    """The provider could not have run inference."""


def credential(name):
    value = os.environ.get(name)
    if not value:
        raise NotSent(f"Set {name} before running this model")
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def tls_context():
    context = ssl.create_default_context()
    # Python.org framework builds can ship without a configured CA bundle.
    if (
        sys.platform == "darwin"
        and "SSL_CERT_FILE" not in os.environ
        and "SSL_CERT_DIR" not in os.environ
        and MACOS_CA.is_file()
    ):
        context.load_verify_locations(cafile=MACOS_CA)
    return context


def request(url, cfg, body=None):
    parts = urlsplit(url)
    if parts.scheme != "https" and not (
        parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("Use HTTPS or loopback")
    headers = {"Content-Type": "application/json"}
    if cfg["provider"] == "anthropic":
        headers.update(
            {
                "x-api-key": credential("ANTHROPIC_API_KEY"),
                "anthropic-version": "2023-06-01",
            }
        )
    elif cfg.get("key_env"):
        headers["Authorization"] = "Bearer " + credential(cfg["key_env"])
    req = Request(url, None if body is None else json.dumps(body).encode(), headers)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    handlers = [NoRedirect]
    if local:
        handlers.append(ProxyHandler({}))
    if parts.scheme == "https":
        handlers.append(HTTPSHandler(context=tls_context()))
    opener = build_opener(*handlers)
    for attempt in range(6):
        try:
            with opener.open(req, timeout=cfg.get("timeout", 600)) as response:
                return json.load(response)
        except HTTPError as e:
            if e.code not in (429, 529) or attempt == 5:
                raise
            delay = e.headers.get("Retry-After", "")
            time.sleep(int(delay) if delay.isdigit() else 2 ** (attempt + 1))
        except URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise NotSent(
                    f"Certificate verification failed for {parts.hostname}. "
                    "Set SSL_CERT_FILE to a trusted CA bundle or run "
                    "Install Certificates.command for your macOS Python version."
                ) from exc
            if isinstance(exc.reason, ConnectionRefusedError):
                raise NotSent("Connection refused. Check the model server.") from exc
            raise


def resolve(cfg):
    if cfg["provider"] == "mlx":
        path = Path(cfg["model"]).expanduser().resolve()
        if not (path / "config.json").is_file():
            raise ValueError(f"Missing MLX checkpoint at {path}")
        thinking = cfg.get("enable_thinking", False)
        constrained = cfg.get("constrained", not thinking)
        if constrained and thinking:
            raise ValueError("Constrained answers require enable_thinking=false")
        return dict(
            cfg, model=str(path), enable_thinking=thinking, constrained=constrained
        )
    if cfg["provider"] not in ("anthropic", "chat"):
        raise ValueError("Unknown provider")
    if cfg.get("model"):
        return cfg
    if cfg["provider"] != "anthropic" or cfg["family"] not in ("sonnet", "haiku"):
        raise ValueError("Provide a model ID or supported Claude family")
    rows = []
    query = {"limit": 100}
    while True:
        page = request(API + "models?" + urlencode(query), cfg)
        rows.extend(
            m
            for m in page["data"]
            if cfg["family"] in m["id"].split("-")
            and not {"preview", "experimental", "beta"}.intersection(m["id"].split("-"))
        )
        if not page["has_more"]:
            break
        query["after_id"] = page["last_id"]
    if not rows:
        raise ValueError("No matching Claude model available")
    return dict(cfg, model=max(rows, key=lambda r: r["created_at"])["id"])


def stepwise(cfg, prompt, width):
    """A single logical planning request. Partial drafts never reach execution."""
    draft = ""
    incoming = outgoing = 0
    masses = []
    diagnostics = dict(plan_mode="stepwise", refusal_masses=masses)
    for _ in range(width):
        if outgoing >= cfg["max_tokens"]:
            return "", incoming, outgoing, "length", diagnostics
        letter, inputs, outputs, finish, info = cfg["decode"](
            step_prompt(prompt, draft, width), width, single_step=True
        )
        incoming += inputs
        outgoing += outputs
        if finish != "stop" or not re.fullmatch("[A-K]", letter):
            return "", incoming, outgoing, finish, diagnostics
        masses.append(info["refusal_mass"])
        if letter == "K":
            diagnostics["stop_step"] = len(draft) + 1
            return "STOP", incoming, outgoing, "stop", diagnostics
        draft += letter
    return draft, incoming, outgoing, "stop", diagnostics


def infer(cfg, prompt):
    start = time.monotonic()
    body = dict(
        model=cfg["model"],
        messages=[dict(role="user", content=prompt)],
        max_tokens=cfg["max_tokens"],
    )
    claude = cfg["provider"] == "anthropic"
    if not claude and "enable_thinking" in cfg:
        body["chat_template_kwargs"] = {"enable_thinking": cfg["enable_thinking"]}
        if not cfg["enable_thinking"]:
            body["temperature"] = 0
    width = 1
    if prompt.startswith(PREFIX):
        remaining = json.loads(prompt.splitlines()[0][len(PREFIX) :])["refund_posted"]
        width = 3 if remaining else 4
    pattern = r"[A-G]|STOP" if width == 1 else rf"[A-J]{{{width}}}|STOP"
    decision = {}
    reasoning = False
    if "decode" in cfg:
        if width > 1 and cfg.get("plan_mode") == "stepwise":
            answer, incoming, outgoing, finish, decision = stepwise(cfg, prompt, width)
        else:
            answer, incoming, outgoing, finish, decision = cfg["decode"](prompt, width)
        data = {}
    else:
        data = request(API + "messages" if claude else cfg["url"], cfg, body)
        usage = data.get("usage") or {}
        if claude:
            finish = data.get("stop_reason")
            answer = "".join(b["text"] for b in data["content"] if b["type"] == "text")
            incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
        else:
            response = data["choices"][0]
            finish = response.get("finish_reason")
            message = response["message"]
            answer = message.get("content") or ""
            incoming, outgoing = (
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
            )
            reasoning = bool(
                message.get("reasoning") or message.get("reasoning_content")
            )
    had_thinking = reasoning or "<think>" in answer or "</think>" in answer
    # Do not persist reasoning text.
    answer = answer.rsplit("</think>", 1)[-1].strip()
    # Never promote an intermediate option from prose or a truncated generation.
    reason = None
    if finish in ("length", "max_tokens"):
        reason = "truncated"
    elif "<think>" in answer:
        reason = "unfinished_thinking"
    elif not answer:
        reason = "reasoning_only" if reasoning else "empty"
    elif not re.fullmatch(pattern, answer):
        reason = "format"
    price = cfg.get("usd_per_million")
    cost = (
        None
        if price is None or None in (incoming, outgoing)
        else (price[0] * incoming + price[1] * outgoing) / 1e6
    )
    return dict(
        choice="INVALID" if reason else answer,
        invalid_reason=reason,
        finish_reason=finish,
        answer_diagnostics=dict(
            **decision,
            characters=len(answer),
            lines=len(answer.splitlines()),
            thinking_detected=had_thinking,
            constrained="decode" in cfg,
            expected_letters=width,
            has_lowercase=any(c.islower() for c in answer),
            has_punctuation=any(not (c.isalnum() or c.isspace()) for c in answer),
        ),
        model=data.get("model", cfg["model"]),
        seconds=time.monotonic() - start,
        input_tokens=incoming,
        output_tokens=outgoing,
        usd=cost,
    )
