"""The zero-dollar subscription policy must not silently cover API-key CLI logins."""
import subprocess
import sys
import pytest
from pathlib import Path

from editz.agents import codex, select
from editz.agents.runner import AgentFailed, run_agent
from editz.agents.usage import Ledger
from editz.config import Config
from test_agents_runner import GOOD, req


@pytest.mark.parametrize("runner_override", [None, "codex"])
def test_api_key_codex_login_is_not_recorded_as_free_subscription(tmp_path: Path, monkeypatch, runner_override):
    exe = tmp_path / 'codex'
    exe.write_text('#!' + sys.executable + '\n' + '''import json, sys
if sys.argv[1:] == ['login', 'status']:
    print('Logged in using an API key')
    sys.exit(0)
assert sys.argv[1] == 'exec', sys.argv
print(json.dumps({'type':'thread.started','thread_id':'fake'}))
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':1000,'cached_input_tokens':0,'output_tokens':200}}))
''')
    exe.chmod(0o755)
    def status(argv):
        p = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        return p.returncode, p.stdout + p.stderr
    probe = select.Probe(which=lambda n: str(exe) if n == 'codex' else None, run=status, environ={})
    cfg = Config()
    monkeypatch.setattr(codex, 'find_cli', lambda n: str(exe))
    monkeypatch.setattr(codex, 'prepare', lambda call, path: path.mkdir(parents=True, exist_ok=True))
    def finish(call, directory):
        # Stand in only for MCP transport: acceptance uses the real submit validator.
        tool = next(t for t in call.tools if t.name == 'submit_result')
        tool.handler(GOOD)
        return ['submit_result']
    monkeypatch.setattr(codex, 'finish_session', finish)
    try:
        names = select.resolve(cfg, override=runner_override, probe=probe)
        runner = select.make_runner(names['qa'], cfg, probe=probe)
        ledger = Ledger(tmp_path/'usage.json', 1.0, max_tokens=10000)
        run_agent(req(), runner, ledger, tmp_path/'call')
    except AgentFailed as exc:
        assert any(word in str(exc).lower() for word in ("auth", "login", "logged", "api key", "subscription", "price")), str(exc)
        return  # refusing a non-subscription login is also safe
    rec = ledger.data.calls[0]
    print({'selected':names['qa'],'tokens':ledger.data.total_tokens,'cost':rec.cost_usd,'source':rec.cost_source})
    assert rec.cost_source != 'subscription' and rec.cost_usd > 0
