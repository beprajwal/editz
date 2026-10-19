"""Token and cost accounting per agent call -> runs/<ts>/usage.json, with hard per-run budgets.

Costs are client-side estimates, not billing data. The API-key sdk runner never treats unknown cost as free: a
call that used tokens but reported no cost is charged tokens x [agents.prices] or its cap (editz/agents/pricing.py;
each call's cost_source says which). Subscription runners (claude-code, codex) are $0 per call
(cost_source "subscription") unless the user priced the model, then tokens x price ("estimated"); their hard
limits are tokens, turns and time. The dollar cap is
enforced twice: no call starts once the run has spent its budget, and every call gets max_budget_usd =
min(the agent's per-call cap, what is left), so a call stops itself near the remaining budget. The token cap
([agents] max_tokens_per_run, input + output + cache writes) stops new calls for every runner.
"""
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from editz.fsutil import write_json


RESERVE = 0.05  # share of [agents] max_usd_per_run never handed to a single call


class BudgetExceeded(Exception):
    pass


class CallRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    n: int
    agent: str
    stage: str
    reel: int | None
    model: str
    session: int  # 1, or 2 for the retry
    subtype: str  # the SDK result subtype (success, error_max_turns, ...)
    accepted: bool  # a valid submit_result arrived in this session
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    turns: int
    cost_source: str = "sdk"  # sdk | subscription ($0, tokens are the limit) | estimated | cap (sdk: never free)
    images: int
    tool_calls: list[str]
    is_error: bool = False  # the SDK reported an error result (or the session died before one)
    note: str | None = None  # e.g. "cost not reported: charged the call's cap"
    runner: str | None = None  # sdk, claude-code, codex or interactive (None: a test runner)
    auth: str | None = None  # subscription | api_key | unknown: the login's billing, detected for this run
    duration_s: float
    started_at: datetime


class UsageFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    max_usd: float
    max_tokens: int | None = None
    total_usd: float = 0.0
    total_tokens: int = 0  # input + output + cache writes (cache reads are cheap and not counted)
    by_agent: dict[str, float] = {}
    calls: list[CallRecord] = []
    stopped: str | None = None  # why the run hit the budget, if it did


class Ledger:
    def __init__(self, path: Path, max_usd: float, max_tokens: int | None = None):
        self.path = path
        self.data = UsageFile(max_usd=max_usd, max_tokens=max_tokens)
        self._save()

    @property
    def spent(self) -> float:
        return self.data.total_usd

    def remaining(self) -> float:
        return max(0.0, self.data.max_usd - self.data.total_usd)

    def cap(self, per_call: float) -> float:
        """The SDK's max_budget_usd for one call. A call ends in the turn that crosses its budget, so one turn
        may overshoot; keeping RESERVE of the run's budget out of the cap makes the run total overshoot less."""
        reserve = self.data.max_usd * RESERVE
        return round(min(per_call, max(0.01, self.remaining() - reserve)), 4)

    def tokens_cap(self, per_call: int) -> int:
        """A call's token cap: its own, and never more than the run has left (so a subscription run, whose dollars
        stay at $0, still stops at [agents] max_tokens_per_run during a call, not only before the next one)."""
        if self.data.max_tokens is None:
            return per_call
        left = max(1, self.data.max_tokens - self.data.total_tokens)
        return min(per_call, left) if per_call else left

    def check(self, agent: str) -> None:
        """Refuse to start a call once the run's budget (dollars, or tokens) is spent."""
        if self.data.max_tokens is not None and self.data.total_tokens >= self.data.max_tokens:
            self.data.stopped = f"token budget of {self.data.max_tokens} spent before the {agent} call"
            self._save()
            raise BudgetExceeded(f"agent token budget spent: {self.data.total_tokens} of {self.data.max_tokens} "
                                 f"tokens, so no new {agent} call starts ([agents] max_tokens_per_run)")
        reserve = max(0.01, self.data.max_usd * RESERVE)
        if self.remaining() < reserve:
            self.data.stopped = f"budget of ${self.data.max_usd:.2f} spent before the {agent} call"
            self._save()
            raise BudgetExceeded(f"agent budget spent: ${self.spent:.2f} of ${self.data.max_usd:.2f}; less than the "
                                 f"${reserve:.2f} reserve is left, so no new {agent} call starts "
                                 f"([agents] max_usd_per_run, or --budget-usd)")

    def record(self, **fields) -> CallRecord:
        rec = CallRecord(n=len(self.data.calls) + 1, started_at=fields.pop("started_at", datetime.now(UTC)),
                         **fields)
        self.data.calls.append(rec)
        self.data.total_usd = round(self.data.total_usd + rec.cost_usd, 6)
        self.data.total_tokens += rec.input_tokens + rec.output_tokens + rec.cache_write_tokens
        self.data.by_agent[rec.agent] = round(self.data.by_agent.get(rec.agent, 0.0) + rec.cost_usd, 6)
        self._save()
        return rec

    def _save(self) -> None:
        write_json(self.path, self.data.model_dump(mode="json"))
