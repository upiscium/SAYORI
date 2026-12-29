"""How much of the plan is used, as Claude says it with its answers. Nothing is asked for it.

The CLI passes on the limits that came with an answer (`rate_limit_event`). `unifiedWindows` holds
each window; the SDK gives it only in `raw`, and it may lack the five hours or be missing.
"""

from typing import Any

from claude_agent_sdk import RateLimitInfo

WINDOWS = ("five_hour", "seven_day")


def windows(info: RateLimitInfo) -> dict[str, dict[str, float]]:
    """What is known of each window: the part used (1.0 is all) and when it starts again."""
    out = {}
    given = info.raw.get("unifiedWindows")
    for name in WINDOWS:
        one: Any = given.get(name) if isinstance(given, dict) else None
        if not isinstance(one, dict) and info.rate_limit_type == name:
            one = {"utilization": info.utilization, "resetsAt": info.resets_at}
            if info.status == "rejected":
                one["utilization"] = 1.0
        if isinstance(one, dict):
            used, at = one.get("utilization"), one.get("resetsAt")
            if isinstance(used, int | float) and isinstance(at, int | float):
                out[name] = {"used": max(0.0, float(used)), "resets_at": float(at)}
    return out
