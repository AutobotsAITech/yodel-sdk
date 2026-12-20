"""Allowed durable transitions. The operation row is locked until the audit commits."""

from .policy import require

OPEN = {"TRANSMITTING", "OUTCOME_UNKNOWN", "PENDING", "DELIVERED"}
FINAL = {
    "NO_EFFECT",
    "RELEASED",
    "VERIFIED",
    "VIOLATION",
    "NOT_DELIVERED",
    "READ_FAILED",
    "READ_COMPLETED",
    "COMMITTED",
}

# Each entry describes the only valid projection and the allowed preceding phases.
RULES = {
    "REVIEWED": ("NONE", "EMPTY", "OPEN", {"REVIEWED"}),
    "RESERVED": ("NONE", "HELD", "OPEN", {"REVIEWED"}),
    "RELEASED": ("EXCLUDED", "SETTLED", "CLOSED", {"REVIEWED", "RESERVED"}),
    "COMMITTED": ("NONE", "SETTLED", "CLOSED", {"RESERVED"}),
    "ADMITTED": ("ARMED", "PARTIAL", "OPEN", {"RESERVED"}),
    "TRANSMITTING": ("POSSIBLE", "PARTIAL", "OPEN", {"ADMITTED"}),
    "NO_EFFECT": ("EXCLUDED", "SETTLED", "CLOSED", OPEN | {"ADMITTED"}),
    "VIOLATION": (
        "EXCLUDED",
        "FROZEN",
        "RECONCILING",
        OPEN | {"NO_EFFECT", "VERIFIED", "NOT_DELIVERED", "VIOLATION"},
    ),
    **{
        phase: ("POSSIBLE", "PARTIAL", "RECONCILING", OPEN)
        for phase in OPEN - {"TRANSMITTING"}
    },
    **{
        phase: ("EXCLUDED", "SETTLED", "CLOSED", OPEN)
        for phase in {"READ_COMPLETED", "READ_FAILED", "VERIFIED", "NOT_DELIVERED"}
    },
}


def predecessors(phase: str, sender: str, accounting: str, closure: str) -> list[str]:
    require(
        phase in RULES and RULES[phase][:3] == (sender, accounting, closure),
        "STATE_CONFLICT",
    )
    return sorted(RULES[phase][3])
