"""LOG_DETAIL: the detailed-log switch.

When on (the registry bool spelling: 1, true, yes or on), stages print the extra lines
that explain a decision -- the publish gate's checklist, the caption lane's match, gate_fix's
attempts. Off by default, so the normal log is unchanged and costs nothing.
"""

import os

_ON = ("1", "true", "yes", "on")


def enabled() -> bool:
    """True when LOG_DETAIL is an explicit on spelling (same spellings as the registry bool)."""
    return os.environ.get("LOG_DETAIL", "").strip().lower() in _ON


def log(*a) -> None:
    """Print only when LOG_DETAIL is on."""
    if enabled():
        print(*a, flush=True)
