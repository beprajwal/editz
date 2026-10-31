"""B-NP1: a real MCP subprocess obeys the backend serialized into a Director call.

Run with the target source and tests on PYTHONPATH. Only find_spec('librosa') is simulated missing in
the child; CLI dispatch, call-file loading/rebinding, MCP transport, tool, decoding and NumPy analysis are real.
"""
import json
import os
from pathlib import Path
import shutil
import sys

import anyio
import pytest
pytest.importorskip("mcp")
from mcp import Client, StdioServerParameters  # noqa: E402
from agentfix import context, copy_template, template
from mcpfix import CaptureRunner, capture

import editz
from editz.agents import director
from editz.agents.library_tools import DISCOVERY
from editz.agents.schemas import ScoutFile
from editz.candidates import load_candidates
from editz.config import music_root
from editz.music import cache_dir


@pytest.fixture(scope='module')
def built(tmp_path_factory):
    return template(tmp_path_factory.mktemp('numpy-mcp-template'))


@pytest.mark.parametrize('backend', ['librosa', 'editz'])
def test_serialized_backend_over_real_mcp_process(tmp_path, built, backend):
    project, cfg = copy_template(built, tmp_path)
    cfg.music.beat_backend = backend
    ctx = context(project, cfg, CaptureRunner())
    candidates = load_candidates(project)
    scored = ScoutFile.model_validate_json(json.dumps({
        'candidates_fingerprint': candidates.fingerprint, 'model': 'synthetic',
        'items': [{'candidate': c.id, 'score': 8.0, 'tags': ['reveal'], 'yaw': 0.0, 'pitch': 0.0,
                   'description': 'synthetic candidate'} for c in candidates.candidates]}))
    cap = capture(lambda: director.run_director(ctx, scored, [1], {}))
    saved = json.loads((cap.workdir/'call.json').read_text())
    assert saved['scope']['config']['music']['beat_backend'] == backend
    track = next(iter(saved['binding']['params']['tracks']))
    beat_cache = cache_dir(music_root(cfg))
    shutil.rmtree(beat_cache, ignore_errors=True)  # require real analysis in the success child; forbid cached fallback
    source_root = Path(editz.__file__).resolve().parent.parent
    audit = tmp_path/'child-audit.jsonl'
    wrapper = tmp_path/'serve-with-librosa-absent.py'
    wrapper.write_text('''import importlib.util, json, os, pathlib, runpy, sys
sys.path.insert(0, SOURCE_ROOT)
audit = pathlib.Path(AUDIT_PATH)
real_find_spec = importlib.util.find_spec
def find_spec(name, package=None):
    if name == 'librosa':
        with audit.open('a') as h: h.write(json.dumps({'missing_spec': name})+'\\n')
        return None
    return real_find_spec(name, package)
importlib.util.find_spec = find_spec
import editz
with audit.open('a') as h:
    h.write(json.dumps({'pid': os.getpid(), 'source': editz.__file__, 'mock': "find_spec('librosa') only"})+'\\n')
sys.argv = ['editz', *sys.argv[1:]]
runpy.run_module('editz', run_name='__main__')
'''.replace('SOURCE_ROOT', repr(str(source_root))).replace('AUDIT_PATH', repr(str(audit))))

    async def request():
        params = StdioServerParameters(command=sys.executable,
            args=[str(wrapper), 'mcp-serve', '--call', str(cap.workdir)],
            env={'PYTHONDONTWRITEBYTECODE': '1', 'NO_COLOR': '1', 'TERM': 'dumb'})
        with anyio.fail_after(25):
            async with Client(params) as client:
                tools = [t.name for t in (await client.list_tools()).tools]
                result = await client.call_tool('beats', {'track': track, 'from_s': 0, 'to_s': 10})
                return tools, result

    tools, result = anyio.run(request)
    trace = [json.loads(line) for line in audit.read_text().splitlines()]
    assert trace[0]['pid'] != os.getpid()
    assert Path(trace[0]['source']).resolve() == Path(editz.__file__).resolve()
    assert tools == ['beats', 'text_preview', 'check_plan', *DISCOVERY, "recipe_expand_preview", "asset_schema", "asset_draft", "asset_validate", "asset_save", "asset_fork", "submit_result"]
    text = result.content[0].text
    assert text.startswith('<untrusted_data name="tool_result">')
    payload = json.loads(text.split('\n', 1)[1].rsplit('\n', 1)[0])
    if backend == 'librosa':
        assert result.is_error, payload
        assert 'beat_backend = "librosa"' in payload and '--extra librosa' in payload
        assert 'set beat_backend = "editz"' in payload
        assert any(x.get('missing_spec') == 'librosa' for x in trace)
        assert not list(beat_cache.glob('*.json')), 'explicit librosa must not silently fall back and cache editz'
    else:
        assert not result.is_error, payload
        beats = json.loads(payload)
        assert beats['track'] == track and beats['bpm'] == pytest.approx(120, abs=2)
        assert len(beats['beats']) >= 15 and beats['duration_s'] == pytest.approx(16, abs=0.2)
        cached = [json.loads(p.read_text()) for p in beat_cache.glob('*.json')]
        assert len(cached) == 1 and cached[0]['backend'] == 'editz'
        assert not any(x.get('missing_spec') for x in trace)
    (tmp_path/'verification.json').write_text(json.dumps({'backend': backend, 'tools': tools,
        'is_error': result.is_error, 'result': payload, 'child': trace}, indent=2))
