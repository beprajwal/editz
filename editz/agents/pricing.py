"""Unknown cost is never free. A call that used tokens but reported no cost is charged tokens x the model's
[agents.prices] entry (cost_source "estimated"), else the call's cap ("cap"), so the run's dollar budget always
advances. Used by the sdk runner (a missing SDK cost: an API key is billed per call).

claude-code and codex go through `charge`: $0 unless the user priced the model, but ONLY when a subscription
login is positively confirmed (auth "subscription"); an API-key or unknown login is billed in dollars."""
from editz.agents.runner import CallUsage


def used(u: CallUsage) -> int:
    return u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens


def charge(u: CallUsage, auth: str, model: str, prices: dict, cap: float, lost: bool = False) -> CallUsage:
    """Charge a claude-code / codex call by how the CLI is logged in. Only a positively confirmed subscription
    (auth == "subscription") is $0 unless priced; an API-key or unknown login is billed in dollars (or may be)."""
    if auth == "subscription":
        return charge_subscription(u, model, prices, cap, lost)
    return charge_billed(u, model, prices, cap, lost)


def charge_billed(u: CallUsage, model: str, prices: dict, cap: float, lost: bool = False) -> CallUsage:
    """An API-key (or unconfirmed) login: a figure the CLI reported stands (cost_source "estimated": it is the
    CLI's list-price estimate); otherwise tokens x [agents.prices], else the call's cap. Never $0."""
    if u.cost_usd > 0:
        u.cost_source = "estimated"
    elif lost and used(u) == 0:
        u.cost_usd, u.cost_source = cap, "cap"
    else:
        charge_unreported(u, model, prices, cap)
        if used(u) == 0:  # nothing was used
            u.cost_source = "estimated"
    return u


def charge_subscription(u: CallUsage, model: str, prices: dict, cap: float, lost: bool = False) -> CallUsage:
    """A subscription runner (claude-code on a Claude login, codex on a ChatGPT login): nothing is billed per
    call, so with no price configured for the model the call is $0 (cost_source "subscription") and the hard
    limits are tokens, turns and time. With a price configured ([agents.prices], set by the user) the call is
    tokens x price ("estimated") and the dollar budget applies as well. `lost`: no usage was seen at all (a
    session that died or timed out): with a price the call's cap is charged, without one it stays $0."""
    price = prices.get(model)
    if price is None:
        u.cost_usd, u.cost_source = 0.0, "subscription"
    elif lost and used(u) == 0:
        u.cost_usd, u.cost_source = cap, "cap"
    else:
        u.cost_usd = round((u.input_tokens * price.input + u.output_tokens * price.output
                            + u.cache_read_tokens * price.cache_read + u.cache_write_tokens * price.cache_write)
                           / 1e6, 6)
        u.cost_source = "estimated"
    return u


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
