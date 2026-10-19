"""Plan 5 on Plan 4's bindings: a reel's formats travel in the call file, so `editz mcp-serve` rebuilds exactly
the Cameraman's tools and checks (a landscape reel with a portrait extra format)."""
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from agentfix import context, copy_template, director_plan, fake_stitch, fake_track, template  # noqa: E402
from mcpfix import LoopbackRunner  # noqa: E402
from media import SID, needs_ffmpeg  # noqa: E402

from editz.agents.cameraman import ClipTrack, run_cameraman  # noqa: E402
from editz.agents.callfile import read_call  # noqa: E402
from editz.agents.runner import FakeRunner, FakeStep  # noqa: E402
from editz.agents.served import ServedCall  # noqa: E402
from editz.agents.stills import StitchedClip  # noqa: E402
from editz.config import OutputConfig  # noqa: E402
from editz.edit import ReelPlan  # noqa: E402
from editz.stitch import StitchJob, StitchParams  # noqa: E402
from editz.track import stitched_input  # noqa: E402

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _setup(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = cfg.model_copy(update={"output": OutputConfig(sizes={"9:16": "216x384", "16:9": "384x216"})})
    plan = ReelPlan.model_validate_json(json.dumps({**director_plan(project, cfg), "aspect": "16:9",
                                                    "formats": ["9:16"]}))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched, tracks = {}, {}
    for c, r in zip(plan.clips, results):
        stitched[c.id] = StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
        tf, path = fake_track()(project, stitched_input(project, r["key"]), cfg, c.in_s, c.out_s)
        tracks[c.id] = ClipTrack(tf, str(path.relative_to(project.root)))
    return project, cfg, plan, stitched, tracks


def _script(plan):
    """Look 40 degrees off the subject: inside 16:9 (+-60), outside the 9:16 extra (+-35); then fix 9:16."""
    a = plan.clips[0]
    shared = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 40.0, "pitch": 0.0}]} for c in plan.clips]}
    fixed = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 40.0, "pitch": 0.0}],
                        "overrides": {"9:16": [{"t": c.in_s, "yaw": 0.0, "pitch": 0.0}]}} for c in plan.clips]}
    return lambda call: [FakeStep("stitched_view", {"clip": "a", "t": a.in_s, "yaw": 40.0, "pitch": 0.0}),
                         FakeStep("submit_result", shared), FakeStep("submit_result", fixed)]


def _text(result) -> str:
    """A tool result's text, in-process (ToolResult) or over MCP (CallToolResult)."""
    if hasattr(result, "text"):
        return result.text
    return "".join(c.text for c in result.content if getattr(c, "type", "") == "text")


def test_formats_rebuild_the_same_cameraman_over_mcp(tmp_path: Path, built: Path):
    project, cfg, plan, stitched, tracks = _setup(tmp_path, built)
    aspects = ["16:9", "9:16"]
    fake = FakeRunner({"cameraman": [_script(plan)]})
    loop = LoopbackRunner({"cameraman": [_script(plan)]})
    here = run_cameraman(context(project, cfg, fake, platforms=None, aspects=aspects), 1, plan, stitched, tracks,
                         {}, [])
    there = run_cameraman(context(project, cfg, loop, platforms=None, aspects=aspects), 1, plan, stitched, tracks,
                          {}, [])
    assert here == there and [k.yaw for k in there.clips["a"].overrides["9:16"]] == [0.0]
    here_text, there_text = _text(fake.results[0][1]), _text(loop.results[0][1])  # MCP wraps it as untrusted JSON
    problems = [line for line in here_text.splitlines() if line.startswith("- clip ")]
    assert len(problems) == 3 and all("leaves the 9:16 frame" in m for m in problems)
    assert all(json.dumps(m)[1:-1] in there_text for m in problems)
    assert fake.results[0][0].images[0].label.endswith("in 16:9")  # the reel's own format is the view's default

    workdir = next(p.parent for p in (project.root / "runs").rglob("call.json"))
    cf = read_call(workdir)
    assert cf.scope["aspects"] == aspects and cf.scope["outputs"] == {"16:9": ["youtube"], "9:16": ["reels", "shorts",
                                                                                                    "tiktok"]}
    assert cf.binding["params"]["formats"] == ["16:9", "9:16"]
    served = ServedCall(workdir, cf)
    assert (served.ctx.aspects, served.ctx.outputs) == (aspects, cf.scope["outputs"])
    view = served.tools["stitched_view"]
    assert "aspect" in view.input_schema["properties"]


def test_a_call_file_from_before_plan_5_reopens_as_9x16(tmp_path: Path, built: Path):
    from editz.agents.context import RunContext, RunOptions
    project, cfg = copy_template(built, tmp_path)
    ctx = RunContext.reopen(project, cfg, RunOptions.from_json({"length_s": 6.0, "reels": 1, "auto": True,
                                                                "from_stage": None, "use": [], "must": [],
                                                                "look": None, "font": None, "captions": None,
                                                                "music": None, "platforms": "reels",
                                                                "platform": None}),
                            tmp_path, [SID], ["reels"])
    assert (ctx.aspects, ctx.outputs, ctx.opts.aspects) == (["9:16"], {"9:16": ["reels"]}, [])
    assert ctx.tool_context(tmp_path / "t", None).aspect == "9:16"


def test_resume_carries_the_formats():
    from editz.agents.context import RunOptions
    from editz.cli_agents import _same, saved_flags
    opts = RunOptions(platforms=None, aspects=["9:16", "16:9"])
    assert RunOptions.from_json(opts.to_json()).aspects == ["9:16", "16:9"]
    flags = saved_flags({"options": opts.to_json(), "runner": "sdk", "budget_usd": None})
    assert flags["aspects"] == "9:16,16:9"
    assert _same("aspects", "9:16, 16:9", flags["aspects"]) and not _same("aspects", "16:9,9:16", flags["aspects"])
    old = {k: v for k, v in opts.to_json().items() if k != "aspects"}  # options saved before Plan 5
    assert saved_flags({"options": old})["aspects"] is None and RunOptions.from_json(old).aspects == []


def test_missing_librosa_never_falls_back_in_compose_or_a_reopened_beats_call(tmp_path: Path, monkeypatch):
    """B-NP1 on top of Plan 5: with [music] beat_backend = "librosa" and librosa absent, compose (so a resumed
    `editz run`) and the Director's beats tool in a reopened (`editz mcp-serve`) context fail clearly."""
    from test_compose_formats import cfg_for, reel

    from editz.agents.context import RunContext, RunOptions
    from editz.agents.tools import beats_tool
    from editz.compose import ComposeError, run_compose_all
    from editz.config import Config
    from editz.reframe import run_reframe_all

    cfg = cfg_for(tmp_path)
    cfg.music.beat_backend = "librosa"
    project = reel(tmp_path, ["16:9"])
    run_reframe_all(project, 1, cfg)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    with pytest.raises(ComposeError, match="librosa"):
        run_compose_all(project, 1, cfg)
    assert not list((tmp_path / "music").rglob("*-editz.json")), "no silent fallback to the editz backend"

    again = RunContext.reopen(project, Config.model_validate(json.loads(cfg.model_dump_json())),
                              RunOptions.from_json(RunOptions(platforms=None).to_json()), tmp_path, [SID], ["reels"])
    assert again.cfg.music.beat_backend == "librosa"
    beats = beats_tool(again.tool_context(tmp_path / "t", None), {"t1": tmp_path / "music" / "click.mp3"})
    result = beats.handler({"track": "t1", "from_s": 0, "to_s": 10})
    assert result.is_error and "librosa" in result.text, result
