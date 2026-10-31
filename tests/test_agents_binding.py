"""Bindings: every stage's tools and checks are rebuilt from JSON (kind + params), in-process and from a reopened
run scope, with the same tool names, schemas and verdicts."""
import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, director_plan, scout_script, template
from media import needs_ffmpeg

from editz.agents import director, scout
from editz.agents.binding import Binding, bind, kinds, kinds_of
from editz.agents.context import MustSpec, RunContext, RunOptions
from editz.agents.runner import ImageBudget
from editz.agents.schemas import ScoutFile
from editz.agents.tools import ToolContext
from editz.candidates import load_candidates
from editz.config import Config
from editz.edit import Point

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


class Keep:
    """A runner that keeps each request's AgentCall and answers like the scripted agents."""

    def __init__(self, fake):
        self.fake, self.calls = fake, []

    def run(self, call, workdir):
        self.calls.append(call)
        return self.fake.run(call, workdir)


def test_kinds_are_registered_with_their_tools():
    k = kinds()  # conftest restores the registry, so only the stage modules' kinds are here
    assert sorted(k) == ["asset_review", "cameraman", "colorist_base", "colorist_look",
                         "colorist_look_baseline", "crafter", "director", "qa", "role_asset_requests", "role_notes",
                         "role_plan_patch", "role_sfx_cues", "scout"]
    assert k["director"].tools == ("beats", "text_preview", "check_plan", "library_search", "library_show",
                                   "recipe_expand_preview", "asset_schema", "asset_draft", "asset_validate",
                                   "asset_save", "asset_fork", "role_draft")
    assert k["scout"].tools == k["asset_review"].tools == ()
    assert [x.name for x in kinds_of("colorist")] == ["colorist_base", "colorist_look", "colorist_look_baseline"]


def test_options_round_trip_through_json():
    o = RunOptions(length_s=20, reels=2, must=[MustSpec("A", 1.0, 2.5)], font=("Anton", "Inter"),
                   captions=Point(x=0.5, y=0.25), use=["VID*"], platforms="reels")
    assert RunOptions.from_json(json.loads(json.dumps(o.to_json()))) == o


def test_a_reopened_scope_binds_the_same_tools_and_checks(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    keep = Keep(agents(project, cfg))
    ctx = context(project, cfg, keep)
    cands = load_candidates(project)
    scored = ScoutFile.model_validate_json(json.dumps({"candidates_fingerprint": cands.fingerprint, "model": "m",
                                                      "items": scout_script(project)(None)[0].args["items"]}))
    director.run_director(ctx, scored, [1], {})
    call = keep.calls[0]
    assert call.binding.kind == "director" and call.key and call.scope["options"]["length_s"] == 6.0
    sc = call.scope
    again = RunContext.reopen(project, Config.model_validate(sc["config"]), RunOptions.from_json(sc["options"]),
                              Path(sc["run_dir"]), sc["sources"], sc["platforms"])
    assert again.cfg == ctx.cfg and again.opts == ctx.opts and again.cap_s == ctx.cap_s
    b = bind(again, ToolContext(project, again.cfg, tmp_path / "t", ImageBudget(3), again.platforms),
             Binding.from_json(json.loads(json.dumps(call.binding.to_json()))))
    assert [t.name for t in b.tools] == [t.name for t in call.tools][:-1]
    assert [t.input_schema for t in b.tools] == [t.input_schema for t in call.tools][:-1]
    plan = director_plan(project, cfg)
    out = b.output.model_validate_json(json.dumps({"plans": [plan]}))
    assert b.check(out) == [] and b.state.snapped[0].clips[0].in_s == pytest.approx(4.0, abs=0.06)
    assert any("plan exactly 1 reel(s); got 2" in e for e in b.check(b.output.model_validate_json(json.dumps({"plans": [plan, plan]}))))


def test_the_key_names_the_request_not_the_session(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    a, b = Keep(agents(project, cfg)), Keep(agents(project, cfg))
    for runner in (a, b):
        scout.run_scout(context(project, cfg, runner), out=tmp_path / "s.json")
    assert a.calls[0].key == b.calls[0].key and a.calls[0].session == 1


def test_a_binder_that_drifts_from_its_registration_is_refused(tmp_path: Path, built: Path, monkeypatch):
    from editz.agents import binding

    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, None)
    kind = binding.kinds()["scout"]
    monkeypatch.setitem(binding._KINDS, "scout", binding.Kind("scout", "scout", kind.output, ("beats",), kind.fn))
    with pytest.raises(AssertionError, match="differ from its registration"):
        bind(ctx, ctx.tools(ImageBudget(0)), Binding("scout", {"want": []}))
    with pytest.raises(KeyError):
        bind(ctx, ctx.tools(ImageBudget(0)), Binding("editor", {}))


def test_the_key_counts_image_content(tmp_path: Path):
    from editz.agents.runner import AgentRequest, ImageBlock
    from editz.agents.schemas import QAOutput

    img = tmp_path / "f.png"
    img.write_bytes(b"white")

    def req():
        return AgentRequest(agent="qa", stage="qa", reel=1, model="m", effort="low", max_turns=1, max_usd=1.0,
                            max_images=1, timeout_s=30, system="s", content=["t", ImageBlock(img, "f")],
                            output=QAOutput, submit_help="h")

    key = req().key()
    assert req().key() == key  # unchanged request, unchanged key
    img.write_bytes(b"black")  # same path, other pixels
    assert req().key() != key


def test_a_reopened_director_call_computes_beats_with_the_configured_backend(tmp_path: Path, built: Path, monkeypatch):
    """The beat backend travels in the scope's config: a beats tool rebuilt in another process (editz mcp-serve)
    passes [music] beat_backend explicitly, never the function's default."""
    import editz.agents.tools as tools_mod

    project, cfg = copy_template(built, tmp_path)
    cfg.music.beat_backend = "librosa"
    keep = Keep(agents(project, cfg))
    ctx = context(project, cfg, keep)
    scored = ScoutFile.model_validate_json(json.dumps({
        "candidates_fingerprint": load_candidates(project).fingerprint, "model": "m",
        "items": scout_script(project)(None)[0].args["items"]}))
    director.run_director(ctx, scored, [1], {})
    sc = keep.calls[0].scope
    again = RunContext.reopen(project, Config.model_validate(sc["config"]), RunOptions.from_json(sc["options"]),
                              Path(sc["run_dir"]), sc["sources"], sc["platforms"])
    assert again.cfg.music.beat_backend == "librosa"
    seen = []

    def fake_beats_for(path, cache, run=None, backend="auto"):
        seen.append(backend)
        raise RuntimeError("stop here")

    monkeypatch.setattr(tools_mod, "beats_for", fake_beats_for)
    b = bind(again, ToolContext(project, again.cfg, tmp_path / "t", ImageBudget(3), again.platforms),
             Binding.from_json(json.loads(json.dumps(keep.calls[0].binding.to_json()))))
    beats = next(t for t in b.tools if t.name == "beats")
    track = next(iter(keep.calls[0].binding.params["tracks"]))
    with pytest.raises(RuntimeError, match="stop here"):
        beats.handler({"track": track, "from_s": 0, "to_s": 10})
    assert seen == ["librosa"]
