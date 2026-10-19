"""Subscription runners (claude-code on a Claude login, codex on a ChatGPT login) are not billed per call: with no
price configured a call is $0 (cost_source "subscription") and tokens, turns and time are the hard limits; with a
price the call is estimated and the dollar budget applies too. The API-key sdk runner never treats cost as free."""
from pathlib import Path

import pytest

from editz.agents.pricing import charge_subscription, charge_unreported
from editz.agents.runner import AgentCall, CallUsage, FakeRunner, FakeStep, run_agent
from editz.agents.schemas import QAOutput
from editz.agents.usage import Ledger
from editz.config import Config, ModelPrice, configured_prices, load_config
from tests.test_agents_runner import GOOD, req

PRICE = {"m": ModelPrice(input=1.0, output=4.0, cache_read=0.1, cache_write=2.0)}


def usage() -> CallUsage:
    return CallUsage(input_tokens=1000, output_tokens=200, cache_read_tokens=4000, cache_write_tokens=500)


def test_an_unpriced_subscription_call_is_zero_dollars():
    u = charge_subscription(usage(), "m", {}, 1.0)
    assert (u.cost_usd, u.cost_source) == (0.0, "subscription")
    # lost sessions too: nothing is billed, the time limit is what bounded them
    u = charge_subscription(CallUsage(), "m", {}, 1.0, lost=True)
    assert (u.cost_usd, u.cost_source) == (0.0, "subscription")


def test_a_priced_subscription_call_is_estimated_and_a_lost_one_costs_its_cap():
    u = charge_subscription(usage(), "m", PRICE, 1.0)
    assert u.cost_source == "estimated" and u.cost_usd == pytest.approx((1000 + 800 + 400 + 1000) / 1e6)
    u = charge_subscription(CallUsage(), "m", PRICE, 1.0, lost=True)
    assert (u.cost_usd, u.cost_source) == (1.0, "cap")


def test_the_api_key_runner_is_still_never_free():
    u = charge_unreported(usage(), "unknown", {}, 1.0)
    assert (u.cost_usd, u.cost_source) == (1.0, "cap")


def test_only_prices_the_user_wrote_count(tmp_path: Path):
    assert configured_prices(Config()) == {}
    p = tmp_path / "config.toml"
    p.write_text('[agents.prices."gpt-6-luna"]\ninput = 0.5\noutput = 2.0\ncache_read = 0.05\ncache_write = 0.0\n')
    assert set(configured_prices(load_config(p))) == {"gpt-6-luna"}
    p.write_text("[agents]\nrunner = \"codex\"\n")
    assert configured_prices(load_config(p)) == {}


class Capture(FakeRunner):
    def run(self, call: AgentCall, workdir: Path):
        self.caps = getattr(self, "caps", []) + [call.max_tokens]
        return super().run(call, workdir)


def test_the_runs_token_budget_caps_each_call(tmp_path: Path):
    led = Ledger(tmp_path / "usage.json", 100.0, max_tokens=5000)
    assert led.tokens_cap(1_000_000) == 5000 and led.tokens_cap(300) == 300
    runner = Capture({"qa": [[FakeStep("submit_result", GOOD)]]}, cost_usd=0.0)
    run_agent(req(max_tokens=1_000_000), runner, led, tmp_path)  # uses 1100 tokens
    run_agent(req(max_tokens=1_000_000), runner, led, tmp_path)
    assert runner.caps == [5000, 5000 - 1100]
    assert Ledger(tmp_path / "u2.json", 100.0).tokens_cap(7) == 7  # no run budget: the call's own cap
    assert req().output is QAOutput


def test_billing_is_detected_from_the_logins_status():
    from editz.agents.select import Probe, claude_auth, codex_auth

    ok = {"loggedIn": True, "apiProvider": "firstParty"}
    assert claude_auth(True, {**ok, "authMethod": "claude.ai"}, {}) == "subscription"
    assert claude_auth(True, {**ok, "authMethod": "console"}, {}) == "api_key"
    assert claude_auth(True, {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"}, {}) == "api_key"
    assert claude_auth(True, {"loggedIn": True}, {}) == "unknown"
    assert claude_auth(False, {**ok, "authMethod": "claude.ai"}, {}) == "unknown"
    assert claude_auth(True, {**ok, "authMethod": "claude.ai"}, {"ANTHROPIC_AUTH_TOKEN": "x"}) == "unknown"
    assert codex_auth(True, "Logged in using ChatGPT", {}) == "subscription"
    assert codex_auth(True, "Logged in using an API key - sk-***", {}) == "api_key"
    assert codex_auth(True, "Logged in", {}) == "unknown"
    assert codex_auth(True, "Logged in using ChatGPT", {"OPENAI_API_KEY": "sk"}) == "unknown"
    assert codex_auth(False, "Not logged in", {}) == "unknown"
    # detected per Probe (one per run), never cached globally
    answers = iter(["Logged in using ChatGPT", "Logged in using an API key"])
    mk = lambda: Probe(which=lambda n: "/bin/codex", run=lambda argv: (0, next(answers)), environ={})  # noqa: E731
    assert mk().auth("codex") == "subscription" and mk().auth("codex") == "api_key"


def test_make_runner_hands_the_detected_billing_and_the_right_prices(tmp_path, monkeypatch):
    import os

    from editz.agents.select import Probe, make_runner

    bin_dir = tmp_path / "bin"  # fake CLIs on an isolated PATH: the runners look their executable up
    bin_dir.mkdir()
    for name in ("claude", "codex"):
        (bin_dir / name).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("HOME", str(tmp_path))  # and no CLI from the host's usual install folders

    cfg = Config()  # the default price table, not set by the user

    def runner(name, status):
        p = Probe(which=lambda n: f"/bin/{n}", run=lambda argv: (0, status), environ={})
        return make_runner(name, cfg, None, p)

    sub = runner("codex", "Logged in using ChatGPT")
    assert sub.auth == "subscription" and sub.prices == {}  # nothing the user priced: $0, tokens are the limit
    api = runner("codex", "Logged in using an API key")
    assert api.auth == "api_key" and api.prices == cfg.agents.prices
    cc = runner("claude-code", '{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty"}')
    assert cc.auth == "subscription" and cc.prices == {}
    cc = runner("claude-code", '{"loggedIn": true, "authMethod": "console"}')
    assert cc.auth == "api_key" and cc.prices == cfg.agents.prices
