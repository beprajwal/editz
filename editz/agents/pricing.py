"""Unknown cost is never free. A call that used tokens but reported no cost is charged tokens x the model's
[agents.prices] entry (cost_source "estimated"), else the call's cap ("cap"), so the run's dollar budget always
advances. Used by the sdk runner (a missing SDK cost), claude-code (a missing Claude Code estimate) and codex
(which reports tokens only)."""
from editz.agents.runner import CallUsage


def used(u: CallUsage) -> int:
    return u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens


def charge_unreported(u: CallUsage, model: str, prices: dict, cap: float) -> CallUsage:
    if u.cost_usd > 0 or used(u) == 0:
        return u
    price = prices.get(model)
    if price is not None:
        u.cost_usd = round((u.input_tokens * price.input + u.output_tokens * price.output
                            + u.cache_read_tokens * price.cache_read + u.cache_write_tokens * price.cache_write)
                           / 1e6, 6)
        u.cost_source = "estimated"
    else:
        u.cost_usd, u.cost_source = cap, "cap"
    u.cost_usd = max(u.cost_usd, 1e-6)
    return u
