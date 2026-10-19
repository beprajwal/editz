"""The token cap is HARD (P4-M8, ported from the independent review; both orders forced explicitly, no sleeps):
a submission accepted before the close stands, one arriving after it is refused. (A timeout is SOFT:
test_agents_timeout_grace.py.)"""
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.agents import claudecode
from editz.agents.binding import Binding
from editz.agents.context import RunContext, RunOptions
from editz.agents.runner import AgentFailed, AgentRequest, run_agent
from editz.agents.schemas import QAOutput
from editz.agents.served import ServedCall
from editz.agents.usage import Ledger
from editz.config import Config
from editz.proc import Supervised
from editz.project import Manifest, Project


@pytest.mark.parametrize('submit_first', [False, True])
def test_cap_submission_order(tmp_path, monkeypatch, submit_first):
    project = Project(tmp_path / 'trip', Manifest(name='trip', created_at=datetime.now(UTC)))
    project.root.mkdir()
    project.save()
    ctx = RunContext.reopen(project, Config(), RunOptions(), project.root / 'runs' / 'review', [], [])
    req = AgentRequest(agent='qa', stage='qa', reel=1, model='test', effort='low', max_turns=2,
                       max_usd=1, max_images=0, max_tokens=10, timeout_s=1, system='Review',
                       content=['Review'], output=QAOutput, submit_help='Submit QA',
                       binding=Binding('qa', {'ids': [], 'room': 30, 'auto': 0}), scope=ctx.scope())
    observed = []
    def controlled_process(argv, stdin, env, cwd, timeout, on_line, close=None, at_deadline=None):
        served = ServedCall(Path(cwd).parent)
        def submit():
            result = served.call('submit_result', {'passed': True, 'notes': 'reviewed'})
            observed.append(result)
        if submit_first:
            submit()
        reason = on_line(json.dumps({'type': 'assistant', 'message': {
            'id': 'over-cap', 'role': 'assistant', 'content': [],
            'usage': {'input_tokens': 11, 'output_tokens': 0}}}))
        assert reason == claudecode.CAPPED
        if not submit_first:
            submit()  # The MCP request arrives after the supervisor has observed the cap.
        return Supervised(0, stopped=reason)
    monkeypatch.setattr(claudecode, 'run_process', controlled_process)
    ledger = Ledger(tmp_path / 'usage.json', 5)
    runner = claudecode.ClaudeCodeRunner(exe='/fake/claude')
    if submit_first:
        assert run_agent(req, runner, ledger, tmp_path / 'call').passed
        assert ledger.data.calls[0].subtype == 'error_max_tokens'
    else:
        with pytest.raises(AgentFailed, match='token cap'):
            run_agent(req, runner, ledger, tmp_path / 'call')
        assert observed[0].is_error
        assert not ledger.data.calls[0].accepted

