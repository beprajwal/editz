from pathlib import Path

import pytest
from agentfix import context, copy_template, template
from media import SID, needs_ffmpeg

from editz.agents import scout
from editz.agents.context import MustSpec, OptionsError, parse_must, select_sources
from editz.agents.runner import FakeRunner, submit
from editz.agents.schemas import ScoutFile
from editz.candidates import Candidate, CandidatesFile, Keyframe, load_candidates, publish_candidates

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def test_scout_batches_and_rejects_strays(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    base = load_candidates(project).candidates[0]
    many = [base.model_copy(update={"id": f"{SID}-{k:07d}", "rank": k + 1}) for k in range(5)]
    publish_candidates(project, CandidatesFile(fingerprint="fp", candidates=many))
    cfg.agents.scout.max_images = 8  # 4 keyframes each -> 2 candidates per batch -> 3 batches

    def answer(call):
        ids = sorted({b.label.split(" kf")[0] for b in call.content if hasattr(b, "label")})
        return submit({"items": [{"candidate": i, "score": 5, "tags": [], "yaw": 0, "pitch": 0,
                                  "description": "x"} for i in ids]})

    wrong = submit({"items": [{"candidate": "nope", "score": 5, "tags": [], "yaw": 0, "pitch": 0,
                               "description": "x"}]})
    runner = FakeRunner({"scout": [lambda c: wrong + answer(c), answer]})
    ctx = context(project, cfg, runner)
    result = scout.run_scout(ctx)
    assert len(runner.calls) == 3 and [c.images for c in runner.calls] == [8, 8, 4]
    assert "unknown ['nope']" in runner.results[0][0].text and len(result.items) == 5
    assert scout.is_current(ctx, load_candidates(project))
    assert ScoutFile.model_validate_json((project.root / "scout.json").read_bytes()).space == "proxy"
    pairs = scout.ranked(ctx, result, load_candidates(project))
    assert [c.rank for c, _ in pairs] == [1, 2, 3, 4, 5]
    assert scout.hint_for(pairs, SID, 5.0, 6.0) == (0.0, 0.0) and scout.hint_for(pairs, "other", 0, 1) == (0.0, 0.0)


def test_keyframe_ordering():
    kf = Keyframe(path="k.jpg", t=1.0, yaw=0, pitch=0, fov=100, kind="direction")
    c = Candidate(id="c", rank=1, source=SID, in_s=0, out_s=2, peak_s=1, score=0.5, content_type="travel",
                  signals={}, golden_hour=False, golden_basis="frames", active_yaw=0,
                  keyframes=[kf, kf.model_copy(update={"kind": "moment", "t": 1.5})])
    assert [k.kind for k in scout.keyframes(c, 2)] == ["moment", "direction"]
    assert scout.summary(c, 1)["keyframes"] == [{"label": "c kf0", "t": 1.5, "yaw": 0, "pitch": 0, "fov": 100,
                                                 "kind": "moment"}]


def test_run_options_parse(tmp_path: Path, built: Path):
    project, _ = copy_template(built, tmp_path)
    assert parse_must(project, f"{SID}@1.5-4") == MustSpec(SID, 1.5, 4.0)
    assert parse_must(project, "VID_20261012_101500_00_007.insv") == MustSpec(SID)
    with pytest.raises(OptionsError, match="no source"):
        parse_must(project, "OTHER.insv")
    with pytest.raises(OptionsError, match="out must be after in"):
        parse_must(project, f"{SID}@4-1")
    assert select_sources(project, ["VID_2026*"]) == [SID]
    with pytest.raises(OptionsError, match="matches no video source"):
        select_sources(project, ["IMG_*"])


def test_use_runs_neither_rescout_nor_clobber(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    base = load_candidates(project).candidates[0]
    other = base.model_copy(update={"id": "S2-0000001", "source": "S2", "rank": 2})
    cands = CandidatesFile(fingerprint="fp", candidates=[base, other])
    publish_candidates(project, cands)

    def answer(call):
        ids = sorted({b.label.split(" kf")[0] for b in call.content if hasattr(b, "label")})
        return submit({"items": [{"candidate": i, "score": 5, "tags": [], "yaw": 0, "pitch": 0,
                                  "description": "x"} for i in ids]})

    runner = FakeRunner({"scout": [answer]})
    ctx = context(project, cfg, runner)
    ctx.sources = [SID]  # --use: one source
    assert not scout.is_current(ctx, cands)
    scout.run_scout(ctx)
    assert scout.is_current(ctx, cands) and len(runner.calls) == 1
    ctx.sources = [SID, "S2"]  # a later full run: only the missing candidate is scored
    assert not scout.is_current(ctx, cands)
    result = scout.run_scout(ctx)
    assert len(runner.calls) == 2 and {i.candidate for i in result.items} == {base.id, "S2-0000001"}
    ctx.sources = [SID]  # a --use run after that: nothing to do, and nothing lost
    assert scout.is_current(ctx, cands)
    assert {i.candidate for i in scout.load_scout(ctx).items} == {base.id, "S2-0000001"}
    assert not scout.is_current(ctx, cands.model_copy(update={"fingerprint": "other"}))


def test_tool_sets_get_their_own_folders(tmp_path: Path, built: Path):
    from editz.agents.runner import ImageBudget

    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}))
    a, b = ctx.tools(ImageBudget(1)), ctx.tools(ImageBudget(1))
    assert a.out("x") != b.out("x") and a.out_dir != b.out_dir and a.out_dir.parent == b.out_dir.parent


def test_forced_scout_rescores_everything(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)

    def answer(call):
        ids = sorted({b.label.split(" kf")[0] for b in call.content if hasattr(b, "label")})
        return submit({"items": [{"candidate": i, "score": 5, "tags": [], "yaw": 0, "pitch": 0,
                                  "description": "x"} for i in ids]})

    runner = FakeRunner({"scout": [answer]})
    ctx = context(project, cfg, runner)
    scout.run_scout(ctx)
    scout.run_scout(ctx)
    assert len(runner.calls) == 1  # reused
    scout.run_scout(ctx, rescore=True)
    assert len(runner.calls) == 2  # `--from scout`
