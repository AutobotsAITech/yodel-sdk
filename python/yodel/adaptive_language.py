"""Controlled English for authenticated task updates. Reject partial parses."""

import re
from .adaptive_rules import Restriction


def interpret(
    text: str, *, actor: str, expires: int, actions: dict[str, str]
) -> Restriction:
    """Host supplies a reviewed phrase dictionary, issuer and session expiry."""
    phrase = text.strip().removesuffix(".")
    match = re.fullmatch(
        r"(?:spend (?:at most|no more than)|limit spending to) \$([0-9]{1,12})(?:\.([0-9]{2}))?",
        phrase,
        re.I,
    )
    if match:
        return Restriction(actor, expires, cap=int(match[1]) * 100 + int(match[2] or 0))
    match = re.fullmatch(r"(?:do not|don't|never) (.+)", phrase, re.I)
    if match and match[1].casefold() in actions:
        return Restriction(actor, expires, deny=actions[match[1].casefold()])
    match = re.fullmatch(
        r'only (.+?) when ([a-zA-Z_][a-zA-Z_0-9]*) is "([^"\n]+)"', phrase, re.I
    )
    if match and match[1].casefold() in actions:
        return Restriction(
            actor, expires, require=(actions[match[1].casefold()], match[2], match[3])
        )
    raise ValueError("CLARIFY_RESTRICTION")
