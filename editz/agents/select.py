"""Which runner runs each agent: `editz run --runner`, else [agents.<name>] runner, else [agents] runner.

- sdk: the Claude Agent SDK with ANTHROPIC_API_KEY (`uv sync --extra agents`), the strictest lock-down;
- claude-code: headless `claude -p` on your Claude Code login;
- codex: `codex exec` on your Codex login, model from [agents.<name>] codex_model;
- interactive: no model is called by editz; the task waits for a Claude Code or Codex session (exit code 10);
- auto (default): claude-code if `claude` is on PATH and logged in, else codex if `codex` is on PATH and logged
  in, else sdk if ANTHROPIC_API_KEY is set, else an error naming all three. Interactive is never picked by auto.
The login checks run `claude auth status --json` and `codex login status` (no model call, nothing changes).
"""
import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from editz.agents.binding import AGENTS
from editz.agents.external import find_cli
from editz.agents.runner import AgentCall, AgentFailed, RunOutcome
from editz.config import Config, configured_prices

RUNNERS = ("auto", "claude-code", "codex", "sdk", "interactive")
ROLES = "roles"  # the routing key of every dynamic role (x-<slug>)
PROBE_TIMEOUT = 20


def claude_auth(ok: bool, data: dict, environ: dict[str, str]) -> str:
    """`claude auth status --json`: a claude.ai (OAuth) login on Anthropic's own API is a subscription; any other
    named method is billed per call; a third-party provider or a token/key in the environment is not trusted."""
    if not ok:
        return "unknown"
    if any(environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                                    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")):
        return "unknown"
    method, provider = data.get("authMethod"), data.get("apiProvider")
    if not method:
        return "unknown"
    return "subscription" if method == "claude.ai" and provider in (None, "firstParty") else "api_key"


def codex_auth(ok: bool, out: str, environ: dict[str, str]) -> str:
    """`codex login status`: "Logged in using ChatGPT" is a subscription, "... using an API key" is billed."""
    low = out.lower()
    if not ok:
        return "unknown"
    if "api key" in low:
        return "api_key"
    if "chatgpt" in low and not any(environ.get(k) for k in ("CODEX_API_KEY", "OPENAI_API_KEY")):
        return "subscription"
    return "unknown"


@dataclass
class Probe:
    """What is installed and logged in. Tests replace which/run/environ."""

    which: Callable[[str], str | None] = find_cli
    run: Callable[[list[str]], tuple[int, str]] | None = None
    environ: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    _cache: dict[str, tuple[bool, str]] = field(default_factory=dict)
    _auth: dict[str, str] = field(default_factory=dict)

    def _run(self, argv: list[str]) -> tuple[int, str]:
        if self.run is not None:
            return self.run(argv)
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=PROBE_TIMEOUT, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, str(e)
        return p.returncode, p.stdout + p.stderr

    def claude(self) -> tuple[bool, str]:
        if "claude" not in self._cache:
            exe = self.which("claude")
            if exe is None:
                self._cache["claude"] = (False, "`claude` is not on PATH")
            else:
                code, out = self._run([exe, "auth", "status", "--json"])
                try:
                    data = json.loads(out[out.index("{"):])
                except ValueError:
                    data = {}
                ok = code == 0 and data.get("loggedIn") is True
                how = data.get("authMethod") or "unknown"
                self._auth["claude"] = claude_auth(ok, data, self.environ)
                self._cache["claude"] = (ok, f"logged in ({how})" if ok else "not logged in: run `claude auth login`")
        return self._cache["claude"]

    def codex(self) -> tuple[bool, str]:
        if "codex" not in self._cache:
            exe = self.which("codex")
            if exe is None:
                self._cache["codex"] = (False, "`codex` is not on PATH")
            else:
                code, out = self._run([exe, "login", "status"])
                ok = code == 0 and "logged in" in out.lower() and "not logged in" not in out.lower()
                self._auth["codex"] = codex_auth(ok, out, self.environ)
                self._cache["codex"] = (ok, out.strip().splitlines()[-1] if ok and out.strip() else
                                        "not logged in: run `codex login`")
        return self._cache["codex"]

    def auth(self, name: str) -> str:
        """How `claude` or `codex` is logged in, detected now (a Probe is built per run, nothing is cached across
        runs): "subscription" only when positively confirmed, "api_key" when it is an API-key/console login,
        else "unknown". Only "subscription" makes a call $0 (editz/agents/pricing.py)."""
        (self.claude if name == "claude" else self.codex)()
        return self._auth.get(name, "unknown")

    def api_key(self) -> tuple[bool, str]:
        ok = bool(self.environ.get("ANTHROPIC_API_KEY"))
        return ok, "ANTHROPIC_API_KEY is set" if ok else "ANTHROPIC_API_KEY is not set"


def wanted(cfg: Config, agent: str, override: str | None) -> str:
    return override or getattr(cfg.agents, agent).runner or cfg.agents.runner


SYSTEM_PROBE: Callable[[], Probe] = Probe  # tests swap in a probe that finds nothing


def resolve(cfg: Config, override: str | None = None, probe: Probe | None = None) -> dict[str, str]:
    """agent -> runner name, with auto decided once for the whole run."""
    if override is not None and override not in RUNNERS:
        raise AgentFailed(f"--runner must be one of {', '.join(RUNNERS)}")
    probe = probe or SYSTEM_PROBE()
    out, auto = {}, None
    for agent in AGENTS:
        name = wanted(cfg, agent, override)
        if name == "auto":
            auto = auto or pick_auto(probe)
            name = auto
        out[agent] = name
    # dynamic roles (agents x-<slug>): [roles] runner, else whoever runs the Director (it chose them)
    role = override or cfg.roles.runner
    out[ROLES] = (auto or pick_auto(probe)) if role == "auto" else role or out["director"]
    return out


def pick_auto(probe: Probe) -> str:
    tried = []
    for name, check in (("claude-code", probe.claude), ("codex", probe.codex), ("sdk", probe.api_key)):
        ok, why = check()
        if ok:
            return name
        tried.append(f"{name}: {why}")
    raise AgentFailed("no agent runner is available (" + "; ".join(tried) + "). Log in to Claude Code "
                      "(`claude auth login`) or Codex (`codex login`), set ANTHROPIC_API_KEY, or use "
                      "--runner interactive inside a Claude Code session")


class RoutedRunner:
    """One runner per agent (built on first use), so a run can mix them."""

    def __init__(self, names: dict[str, str], factory: Callable[[str], object]):
        self.names, self.factory, self._made = dict(names), factory, {}

    def runner_for(self, agent: str):
        name = self.names[ROLES if agent.startswith("x-") and agent not in self.names else agent]
        if name not in self._made:
            self._made[name] = self.factory(name)
        return self._made[name]

    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        return self.runner_for(call.agent).run(call, workdir)


def make_runner(name: str, cfg: Config, project_root: Path | None = None, probe: Probe | None = None):
    """The runner object for a name; raises AgentFailed with an install/login hint when it can't run. The login's
    billing (subscription or API key) is detected here, so once per run, and decides how calls are charged."""
    if name == "sdk":
        from editz.agents.sdk import SdkRunner

        return SdkRunner(prices=cfg.agents.prices)
    if name == "claude-code":
        from editz.agents.claudecode import ClaudeCodeRunner

        auth = (probe or SYSTEM_PROBE()).auth("claude")
        return ClaudeCodeRunner(prices=configured_prices(cfg) if auth == "subscription" else cfg.agents.prices,
                                auth=auth)
    if name == "codex":
        from editz.agents.codex import CodexRunner

        auth = (probe or SYSTEM_PROBE()).auth("codex")
        return CodexRunner({**{a: getattr(cfg.agents, a).codex_model for a in AGENTS}, ROLES: cfg.roles.codex_model},
                          prices=configured_prices(cfg) if auth == "subscription" else cfg.agents.prices, auth=auth)
    if name == "interactive":
        from editz.agents.interactive import InteractiveRunner

        if project_root is None:
            raise AgentFailed("the interactive runner needs a project")
        return InteractiveRunner(project_root)
    raise AgentFailed(f"unknown runner {name!r}")
