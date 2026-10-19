"""Changed pixels at the same image path are a new request (P4-M6, ported from the independent review): an
earlier interactive approval of the old frame is never reused."""
import struct
import zlib
from datetime import UTC, datetime

from editz.agents.binding import Binding
from editz.agents.context import RunContext, RunOptions
from editz.agents.interactive import AwaitingAgent, InteractiveRunner
from editz.agents.runner import AgentRequest, ImageBlock, run_agent
from editz.agents.schemas import QAOutput
from editz.agents.served import ServedCall
from editz.agents.usage import Ledger
from editz.config import Config
from editz.project import Manifest, Project


def png(path, color):
    def chunk(kind, data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    path.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR', struct.pack('>IIBBBBB',1,1,8,2,0,0,0))
                     +chunk(b'IDAT',zlib.compress(b'\0'+bytes(color)))+chunk(b'IEND',b''))


def test_changed_image_requires_new_interactive_review(tmp_path):
    project = Project(tmp_path / 'trip', Manifest(name='trip', created_at=datetime.now(UTC)))
    project.root.mkdir()
    project.save()
    ctx = RunContext.reopen(project, Config(), RunOptions(), project.root / 'runs' / 'review', [], [])
    image = project.root / 'qa-frame.png'
    png(image, (255,255,255))
    def request():
        return AgentRequest(agent='qa', stage='qa', reel=1, model='test', effort='low', max_turns=2,
                            max_usd=1, max_images=1, timeout_s=1, system='Review the draft',
                            content=['Review the draft',ImageBlock(image,'t=0s')], output=QAOutput,
                            submit_help='Submit QA', binding=Binding('qa',{'ids':[],'room':30,'auto':0}),
                            scope=ctx.scope())
    req = request()
    old_key = req.key()
    ledger = Ledger(tmp_path/'usage.json', 5)
    try:
        run_agent(req, InteractiveRunner(project.root), ledger, tmp_path/'first')
    except AwaitingAgent as e:
        folder = e.pending['dir']
    else:
        raise AssertionError('expected a new task')
    from pathlib import Path
    accepted = ServedCall(Path(folder)).call('submit_result', {'passed':True, 'notes':'white image checked'})
    assert not accepted.is_error
    png(image, (0,0,0))  # qa.sample_video overwrites f0000.jpg at the same path after a new draft
    revised = request()
    try:
        result = run_agent(revised, InteractiveRunner(project.root), ledger, tmp_path/'second')
    except AwaitingAgent:
        return
    raise AssertionError(f'changed pixels reused old QA approval: key {old_key} == {revised.key()}, result={result}')
