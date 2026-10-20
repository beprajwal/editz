"""Plan 5: `editz run --aspects ...` with scripted agents: every format end to end, no subset success."""
import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, fake_engines, template
from media import needs_ffmpeg

from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline, StageFailed
from editz.agents.qa import static_issues
from editz.agents.runner import submit
from editz.config import OutputConfig
from editz.edit import load_plan
from editz.textpreview import TextError, libass_ffmpeg

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270"}
FORMATS = ["9:16", "16:9", "4:5"]


def _libass() -> bool:
    try:
        libass_ffmpeg(None)
        return True
    except TextError:
        return False


def _cfg(cfg):
    return cfg.model_copy(update={"output": OutputConfig(sizes=SIZES)})


def test_context_selects_platforms_per_format(tmp_path: Path):
    from agentfix import analysed_project, config
    project = analysed_project(tmp_path)
    ctx = context(project, _cfg(config(tmp_path)), None, platforms=None, aspects=FORMATS)
    assert ctx.aspects == FORMATS and ctx.outputs == {"9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"],
                                                      "4:5": ["feed"]}
    assert ctx.platforms == ["reels", "shorts", "tiktok", "youtube", "feed"] and ctx.cap_s == 140.0
    tools = ctx.tools(None)
    assert (tools.aspect, tools.platforms) == ("9:16", ["reels", "shorts", "tiktok"])
    landscape = context(project, _cfg(config(tmp_path)), None, platforms=None, aspects=["16:9", "9:16"])
    assert (landscape.tools(None).aspect, landscape.tools(None).platforms) == ("16:9", ["youtube"])


def test_qa_names_the_format_of_a_framing_or_caption_problem():
    report = {"captions": [{"text": "hi", "start_s": 1.0, "inside_safe_zone": False}],
              "framing": [{"clip": "a", "track": 2, "label": "kite", "frames": 9, "shown": 10, "first_t": 4.0,
                           "major": True}]}
    caption, lost = static_issues(report, "16:9")
    assert (caption.stage, caption.aspect) == ("compose", "16:9")
    assert (lost.stage, lost.clip, lost.aspect, lost.severity) == ("cameraman", "a", "16:9", "major")
    assert 'overrides["16:9"]' in lost.issue


def test_asset_review_preserves_scripted_draft_qa_retries(tmp_path):
    from types import SimpleNamespace
    from editz.agents.asset_review import AssetReviewOutput
    from editz.agents.runner import Submission
    from editz.agents.schemas import QAOutput

    seen = []
    def verdict(passed):
        def script(call):
            seen.append((call.stage, passed))
            return submit({"passed": passed, "issues": [] if passed else [
                {"stage": "compose", "issue": "caption covers the rider"}]})
        return script

    runner = agents(None, None, qa=[verdict(False), verdict(True)])
    for stage, expected in (("asset-review", False), ("qa", False), ("asset-review", False), ("qa", True)):
        submission = Submission(AssetReviewOutput if stage == "asset-review" else QAOutput)
        call = SimpleNamespace(agent="qa", stage=stage, tools=[submission.tool("submit")])
        runner.run(call, tmp_path)
        assert submission.accepted is not None, submission.errors
        assert submission.accepted.passed is expected
    assert seen == [("qa", False), ("qa", True)]


@pytest.mark.parametrize("path,expected", [
    ("tests/test_cli_agents.py", True),
    ("tests/test_cli_brief.py", True),
    ("tests/test_cli_library.py", False),
    ("tests/library/test_colorist_assets.py", False),
    ("tests/gates/test_validation.py", False),
])
def test_numeric_fixture_covers_only_named_cli_harnesses(path, expected):
    from types import SimpleNamespace
    from agentfix import uses_numeric_fixture
    assert uses_numeric_fixture(SimpleNamespace(template=template), Path(path)) is expected


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _export(project) -> dict:
    from editz import generations
    return json.loads((generations.current(project.root / "reels/1/final") / "export.json").read_text())


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_run_makes_every_format_and_repairs_only_a_lost_file(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)
    runner = agents(project, cfg)
    ctx = context(project, cfg, runner, platforms=None, aspects=FORMATS)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    plan = load_plan(project.root / "reels/1/plan.json")
    assert (plan.aspect, plan.formats) == ("9:16", ["16:9", "4:5"])
    assert all(plan.placed_in(c, f) is not None for c in plan.cues for f in FORMATS)
    for base in ("reframe", "reframe-16x9", "reframe-4x5", "compose", "compose-16x9", "compose-4x5"):
        assert (project.root / "reels/1" / base / "current.json").is_file(), base
    first = _export(project)
    assert first["aspects"] == FORMATS and first["outputs"] == {
        "9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"]}
    qa_call = next(c for c in runner.calls if c.stage == "qa")
    labels = [b.label for b in qa_call.content if hasattr(b, "label")]
    assert any(x.startswith("[16:9] t=") for x in labels) and any(x.startswith("[4:5] t=") for x in labels)
    page = (project.root / "review/reel-1.html").read_text()
    assert "Other formats" in page and "16:9" in page and "4:5" in page

    (Path(first["dir"]) / "youtube.mp4").unlink()  # one format's file lost
    idle = agents(project, cfg)
    Pipeline(context(project, cfg, idle, platforms=None, aspects=FORMATS), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert idle.calls == []
    second = _export(project)
    assert sorted(second["platforms"]) == sorted(first["platforms"])  # every requested format, again
    assert [k for k, e in second["platforms"].items() if not e.get("reused")] == ["youtube"]


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_qa_failing_one_format_redoes_it_and_a_missing_format_fails_the_run(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)

    def fail(call):
        return submit({"passed": False, "issues": [{"stage": "compose", "aspect": "16:9", "time_s": 1.0,
                                                    "issue": "the caption covers the rider in 16:9"}]})

    runner = agents(project, cfg, qa=[fail, lambda call: submit({"passed": True, "issues": []})])
    Pipeline(context(project, cfg, runner, platforms=None, aspects=["9:16", "16:9"]), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert [c.stage for c in runner.calls].count("qa") == 2
    assert _export(project)["aspects"] == ["9:16", "16:9"]

    other, cfg2 = copy_template(built, tmp_path / "other")
    cfg2 = _cfg(cfg2)
    engines = fake_engines(tmp_path / "other")
    from editz.compose import run_compose
    engines.compose = lambda p, n, c, mode, replace: run_compose(p, n, c, mode=mode, replace_text=replace)  # main only
    with pytest.raises(StageFailed, match=r"no 16:9 draft"):
        Pipeline(context(other, cfg2, agents(other, cfg2), platforms=None, aspects=["9:16", "16:9"]),
                 ScriptedConsole([]), engines).run()
    assert not (other.root / "reels/1/final").exists()


def test_qa_frame_quotas():
    from editz.agents.qa import QABudget, frame_quotas
    assert frame_quotas(["9:16", "16:9", "4:5"], "9:16", 11, 3) == {"9:16": 5, "16:9": 3, "4:5": 3}
    assert frame_quotas(["9:16", "16:9"], "16:9", 6, 3) == {"9:16": 3, "16:9": 3}  # exactly the minimum
    with pytest.raises(QABudget, match=r"at least 3 frames per format: 15 images for 5 formats .* max_images is 4; "
                                       r"raise it or use fewer --aspects"):
        frame_quotas(["9:16", "16:9", "4:5", "1:1", "4:3"], "9:16", 4, 3)


def _qa_on(tmp_path: Path, monkeypatch, seconds: float, fps: float, max_images: int, minimum: int,
           formats=("9:16",)):
    """run_qa on real synthetic drafts, with a stand-in agent call that records the images it was shown."""
    import subprocess
    from types import SimpleNamespace

    from editz.agents import qa
    from editz.agents.schemas import QAOutput
    from editz.config import Config
    from editz.project import Project
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=s=64x64:r=10:d={seconds}", "-c:v", "libx264", "-y", str(tmp_path / "draft.mp4")],
                   check=True)
    report = {"duration_s": seconds, "fps": 10, "size": [64, 64], "fingerprint": "d1", "clips": [], "captions": [],
              "beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}}
    monkeypatch.setattr(qa, "load_draft", lambda *a: (tmp_path, report))
    cfg = Config()
    cfg.agents.qa_fps, cfg.agents.qa.max_images, cfg.agents.qa_min_frames_per_format = fps, max_images, minimum
    plan = SimpleNamespace(aspect=formats[0], formats=list(formats[1:]), outputs=lambda: list(formats), clips=[],
                           cues=[], look=None, music=SimpleNamespace(model_dump=lambda **k: {}))
    seen = []
    def shown(*a, **k):  # the request (Plan 3's ctx.request, or Plan 4's ctx.bound): content is the 5th argument
        seen.extend(b.label for b in a[4] if hasattr(b, "label"))
        return None, None

    ctx = SimpleNamespace(project=Project(tmp_path, None), cfg=cfg, agent=lambda _: cfg.agents.qa,
                          request=shown, bound=shown, call=lambda _: QAOutput(passed=True, issues=[]))
    return qa.run_qa(ctx, 1, plan), seen


@needs_ffmpeg
def test_qa_samples_the_minimum_even_at_a_low_rate(tmp_path: Path, monkeypatch):
    """P5-Q1: a 4 s draft at qa_fps 0.25 gave 1 frame; the sampler now reaches the minimum within the quota."""
    out, seen = _qa_on(tmp_path, monkeypatch, 4.0, 0.25, 3, 3)
    assert out.passed and len(seen) == 3
    _, seen = _qa_on(tmp_path, monkeypatch, 4.0, 0.25, 6, 3, formats=("9:16", "16:9"))
    assert [x.split()[0] for x in seen].count("[16:9]") == 3 == [x.split()[0] for x in seen].count("[9:16]")


@needs_ffmpeg
def test_qa_refuses_a_draft_too_short_to_sample(tmp_path: Path, monkeypatch):
    from editz.agents.qa import QABudget
    with pytest.raises(QABudget, match=r"only \d frame\(s\) could be sampled from the 9:16 draft \(0.3s\)"):
        _qa_on(tmp_path, monkeypatch, 0.3, 2.0, 12, 5)


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_adding_a_format_on_a_later_run_redoes_qa_for_every_draft(tmp_path: Path, built: Path):
    from editz import generations
    from editz.agents.qa import qa_current
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)
    first = agents(project, cfg)
    Pipeline(context(project, cfg, first, platforms=None, aspects=["9:16", "16:9"]), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    drafts = {b: generations.current(project.root / "reels/1" / b) for b in ("compose", "compose-16x9")}
    later = agents(project, cfg)
    console = ScriptedConsole([])
    ctx = context(project, cfg, later, platforms=None, aspects=FORMATS)
    Pipeline(ctx, console, fake_engines(tmp_path)).run()
    assert [c.agent for c in later.calls] == ["qa"]  # no new edit, framing or look: only QA, over all three drafts
    assert any("formats now 9:16, 16:9, 4:5" in s for s in console.said)
    assert {b: generations.current(project.root / "reels/1" / b) for b in drafts} == drafts  # reused
    qa_json = json.loads((project.root / "reels/1/qa.json").read_text())
    assert sorted(qa_json["drafts"]) == ["16:9", "4:5", "9:16"]
    assert qa_current(ctx, 1, load_plan(project.root / "reels/1/plan.json"))
    assert _export(project)["aspects"] == FORMATS
    with pytest.raises(StageFailed, match="composed for 9:16; --aspects must start with it"):
        Pipeline(context(project, cfg, agents(project, cfg), platforms=None, aspects=["16:9", "9:16"]),
                 ScriptedConsole([]), fake_engines(tmp_path)).run()


@needs_ffmpeg
def test_cameraman_must_override_a_format_that_loses_the_subject(tmp_path: Path, built: Path):
    """The tracked subject sits at yaw 0. Looking at yaw 33 keeps it in 9:16 (+-35 degrees wide) but not in a 1:2
    format (+-31.9): the shared path is refused until the clip gives 1:2 its own keyframes."""
    from agentfix import director_plan, fake_stitch, fake_track
    from media import SID

    from editz.agents.cameraman import ClipTrack, run_cameraman
    from editz.agents.runner import FakeRunner, FakeStep
    from editz.agents.stills import StitchedClip
    from editz.edit import ReelPlan
    from editz.stitch import StitchJob, StitchParams
    from editz.track import stitched_input

    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps({**director_plan(project, cfg), "formats": ["1:2"]}))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched, tracks = {}, {}
    for c, r in zip(plan.clips, results):
        stitched[c.id] = StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
        tf, path = fake_track()(project, stitched_input(project, r["key"]), cfg, c.in_s, c.out_s)
        tracks[c.id] = ClipTrack(tf, str(path.relative_to(project.root)))
    shared = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 33.0, "pitch": 0.0, "fov": 70.0}]} for c in plan.clips]}
    fixed = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 33.0, "pitch": 0.0, "fov": 70.0}],
                        "overrides": {"1:2": [{"t": c.in_s, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]}} for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [
        FakeStep("stitched_view", {"clip": "a", "t": plan.clips[0].in_s, "yaw": 33.0, "pitch": 0.0, "fov": 70.0, "aspect": "1:2"}),
        FakeStep("submit_result", shared), FakeStep("submit_result", fixed)]]})
    camera = run_cameraman(context(project, cfg, runner, platforms=None, aspects=["9:16", "1:2"]), 1, plan,
                           stitched, tracks, {}, [])
    view = runner.results[0][0].images[0]
    assert view.label.endswith("in 1:2") and view.path.is_file()  # the view tool rendered the 1:2 frame
    rejected = runner.results[0][1].text
    assert runner.results[0][1].is_error and 'leaves the 1:2 frame' in rejected and 'overrides["1:2"]' in rejected
    assert [k.yaw for k in camera.clips["a"].overrides["1:2"]] == [0.0]
    assert any("also in 1:2" in b for b in runner.calls[0].content if isinstance(b, str))


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_a_look_chosen_at_checkpoint_2_keeps_the_qa_verdict(tmp_path: Path, built: Path):
    """Re-composing for the look the person picked re-ties qa.json to the new drafts; a later run calls no agent."""
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)
    runner = agents(project, cfg)
    Pipeline(context(project, cfg, runner, auto=False, platforms=None, aspects=["9:16", "16:9"]),
             ScriptedConsole(["a", "2", "a"]), fake_engines(tmp_path)).run()
    assert load_plan(project.root / "reels/1/plan.json").look == "flat-test"
    idle = agents(project, cfg)
    Pipeline(context(project, cfg, idle, platforms=None, aspects=["9:16", "16:9"]), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert idle.calls == []
