"""Fixtures for the agent tests: an analysed project on synthetic media (probe, telemetry, proxy, real
candidates + keyframes), a scanned music library (a click track), two test fonts, stand-in engines for the
container (stitch) and the vision extra (track), and scripted FakeRunner agents that answer like the real
ones would (calling their tools first, then submit_result)."""
import hashlib
import shutil
from pathlib import Path

import pytest

from fontfix import make_font
from media import SID, click_track, equirect_clip, install_proxy, new_project, write_probe, write_telemetry
from reelfix import frames_entry

from editz.agents.runner import FakeRunner, FakeStep, submit
from editz.beats import beats_for
from editz.candidates import load_candidates, run_candidates
from editz.config import AgentsConfig, Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
from editz.fonts import add_font
from editz.fsutil import write_json
from editz.music import cache_dir, scan
from editz.project import Project, load_project
from editz.track import SubjectTrack, TrackFile, TrackSample, track_path

TRACK_ID = "click"


def uses_numeric_fixture(module, path: Path) -> bool:
    """Only legacy scripted-agent integration modules using this media harness."""
    legacy = (path.name.startswith("test_agents_") and not path.name.startswith("test_agents_live") or
              path.name in {"test_cli_agents.py", "test_cli_brief.py"})
    return (path.parent.name == "tests" and legacy and
            any(getattr(value, "__module__", None) == __name__ for value in vars(module).values()))


def fixture_numeric_validation(manifest, payload, workdir, *, real, **kwargs):
    """Reuse real reel media for baseline look G10; dedicated suites test numeric gates."""
    if (manifest.kind != "look" or manifest.provenance.agent != "colorist" or
            "/colorist-baseline/" not in (manifest.provenance.run or "")):
        return real(manifest, payload, workdir, **kwargs)
    project = next(parent.parent for parent in workdir.parents if parent.name == "authoring")
    still = sorted(project.glob(f"reels/*/looks/*-{manifest.name}.png"))[0]
    video = sorted(project.glob("reels/*/reframe/gen-*/*.mp4"))[0]
    preview = {}
    for key, source, filename in (("video", video, "clip.mp4"), ("still", still, "still.png"),
                                  ("sheet", still, "sheet.png")):
        target = workdir / filename
        shutil.copyfile(source, target)
        preview[key] = str(target)
    return {"content_sha256": manifest.content_sha256, "passed": False, "flags": [],
            "gates": {**{f"G{i}": {"passed": True, "fixture": "scripted agent integration"}
                         for i in range(10)}, "G10": {"passed": False, "status": "pending"}},
            "preview": preview}


@pytest.fixture(autouse=True)
def _agent_numeric_validation(request, monkeypatch):
    """Restore the numeric seam after each test; never replace controller visual QA."""
    if not uses_numeric_fixture(request.module, Path(str(request.fspath))):
        return
    from editz.fx import validation
    real = validation.validate_asset
    monkeypatch.setattr(validation, "validate_asset",
                        lambda manifest, payload, workdir, **kwargs: fixture_numeric_validation(
                            manifest, payload, workdir, real=real, **kwargs))


def config(root: Path, **agents) -> Config:
    return Config(
        paths=PathsConfig(music_dir=root / "music", luts_dir=root / "luts", fonts_dir=root / "fonts",
                          library_dir=root / "assets"),
        output=OutputConfig(sizes={"9:16": "216x384"}),
        reframe=ReframeConfig(interp="line", preset="ultrafast"),
        placement=PlacementConfig(analysis_width=108),
        agents=AgentsConfig(length_tolerance_s=1.5, **agents),
        platforms={"reels": {"video_kbps": 600}},
    )


def write_config(root: Path) -> Path:
    """config.toml matching config(root), for CLI tests (point EDITZ_CONFIG at it)."""
    path = root / "config.toml"
    path.write_text(f'''[paths]
projects_dir = "{root / 'projects'}"
music_dir = "{root / 'music'}"
luts_dir = "{root / 'luts'}"
fonts_dir = "{root / 'fonts'}"
library_dir = "{root / 'assets'}"
[output.sizes]
"9:16" = "216x384"
[reframe]
interp = "line"
preset = "ultrafast"
[placement]
analysis_width = 108
[agents]
length_tolerance_s = 1.5
runner = "sdk"
[platforms.reels]
video_kbps = 600
''')
    return path


def build_library(root: Path) -> None:
    """music/ with one scanned click track (120 BPM, 16 s) and fonts/ with a display and a body font."""
    (root / "music").mkdir(parents=True, exist_ok=True)
    click_track(root / "music" / "click.mp3", bpm=120, seconds=16)
    scan(root / "music")
    add_font(root / "fonts", make_font(root / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root / "fonts", make_font(root / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])


def analysed_project(root: Path) -> Project:
    """projects/trip: one 12 s source at 10 fps with probe, telemetry, a proxy and real candidates."""
    project = new_project(root)
    write_probe(project, fps=10.0, duration_s=12.0)
    write_telemetry(project, duration_s=12.0)
    clip = equirect_clip(root / "eq.mp4")
    install_proxy(project, SID, clip)
    run_candidates(project, Config())
    return project


def template(root: Path) -> Path:
    """Build once per session (see conftest-style use in the tests), copy per test."""
    analysed_project(root)
    build_library(root)
    return root


def copy_template(src: Path, dst: Path) -> tuple[Project, Config]:
    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
    card = dst / "card"
    for link in (dst / "projects" / "trip" / "sources").iterdir():  # re-point the source links at the copy
        target = card / link.resolve().name
        link.unlink()
        link.symlink_to(target)
    return load_project(dst / "projects", "trip"), config(dst)


def context(project: Project, cfg: Config, runner, **opts):
    from editz.agents.context import RunContext, RunOptions  # Task 7

    return RunContext.create(project, cfg, RunOptions(**{"length_s": 6.0, "auto": True, "platforms": "reels",
                                                          **opts}), runner)


# ---- stand-in engines -------------------------------------------------------------------------------------


def fake_stitch(root: Path, calls: list | None = None):
    """Stands in for `editz stitch-frames`: copies frames of the synthetic equirect clip into stitched/<key>/."""
    clip = root / "eq.mp4"

    def stitch(project, cfg, jobs):
        if calls is not None:
            calls.append("stitch")
        out = []
        for job in jobs:
            key = hashlib.sha256(job.model_dump_json().encode()).hexdigest()[:16]
            f0, f1 = round(job.in_s * 10), round(job.out_s * 10)
            if not (project.root / "stitched" / key / "result.json").is_file():
                shutil.rmtree(project.root / "stitched" / key, ignore_errors=True)
                frames_entry(project, key, clip, [(f0, f1)], SID, job.params.model_copy(
                    update={"output_width": 480, "output_height": 240}))
            out.append({"key": key, "source": job.source})
        return out

    return stitch


def fake_track(calls: list | None = None):
    """Stands in for `editz track --stitched`: one stitched-space subject at yaw 0, pitch 0."""
    def track(project, inp, cfg, a, b):
        if calls is not None:
            calls.append("track")
        samples = [TrackSample(t=round(a + k * 0.2, 3), yaw=0.0, pitch=0.0, w_deg=12.0, h_deg=24.0, conf=0.9)
                   for k in range(int((b - a) / 0.2))]
        tf = TrackFile(space="stitched", input=inp.ref, input_fingerprint=inp.fingerprint,
                       stabilization=inp.stabilization, source=inp.source, from_s=a, to_s=b, fps=5.0, model="fake",
                       views=[], tracks=[SubjectTrack(id=1, label="person", score=1.0, samples=samples)], primary=1)
        path = track_path(project, inp, a, b)
        write_json(path, tf.model_dump(mode="json"))
        return tf, path

    return track


def fake_engines(root: Path, calls: list | None = None):
    """Container stages do nothing (the template is analysed already); stitch and track as above."""
    from editz.agents.orchestrator import Engines  # Task 13: only the end-to-end tests need the Engines object

    calls = calls if calls is not None else []

    def noop(name):
        def run(project, cfg, force=False):
            calls.append(f"{name}!" if force else name)
            return False
        return run

    return Engines(probe=noop("probe"), telemetry=noop("telemetry"), proxy=noop("proxy"),
                   candidates=noop("candidates"), stitch=fake_stitch(root, calls), track=fake_track(calls))


# ---- scripted agents --------------------------------------------------------------------------------------


def scout_script(project: Project):
    def script(call):
        return submit({"items": [{"candidate": c.id, "score": 8.0, "tags": ["reveal"], "yaw": c.active_yaw,
                                  "pitch": 0.0, "description": "a test pattern reveal"}
                                 for c in load_candidates(project).candidates]})
    return script


def director_plan(project: Project, cfg: Config, reel: int = 1, hook: str = "WATCH THIS") -> dict:
    """Three 2 s clips (4 beats at 120 BPM) from the one candidate, slightly off the grid: snapping fixes it."""
    info = beats_for(project.root.parent.parent / "music" / "click.mp3", cache_dir(project.root.parent.parent / "music"))
    return {"version": 1, "reel": reel, "clips": [
        {"id": "a", "source": SID, "in_s": 4.0, "out_s": 6.05, "intent": "the dark open"},
        {"id": "b", "source": SID, "in_s": 6.5, "out_s": 8.45, "intent": "the pattern"},
        {"id": "c", "source": SID, "in_s": 9.0, "out_s": 11.0, "intent": "the grey end"}],
        "cues": [{"role": "hook", "text": hook, "start_s": 0.0, "end_s": 1.5},
                 {"role": "caption", "text": "then this", "start_s": 2.5, "end_s": 4.0}],
        "music": {"track": TRACK_ID, "start_s": info.downbeats[0] + 0.03, "reason": "steady beat"},
        "fonts": {"display": "Test Display", "body": "Test Body", "reason": "bold hook, calm captions"}}


def director_script(project: Project, cfg: Config, hooks: list[str] | None = None):
    def script(call):
        reels = sorted({int(x) for x in _reels_of(call)})
        plans = [director_plan(project, cfg, r, (hooks or [f"WATCH THIS {r}" for r in reels])[i])
                 for i, r in enumerate(reels)]
        return [FakeStep("beats", {"track": TRACK_ID, "from_s": 0.0, "to_s": 20.0}),
                FakeStep("check_plan", plans[0]), *submit({"plans": plans})]
    return script


def _reels_of(call) -> list[str]:
    text = next(b for b in call.content if isinstance(b, str) and b.startswith("<task>"))
    inside = text.split("numbered [", 1)[1].split("]", 1)[0]
    return [x.strip() for x in inside.split(",")]


def colorist_script(clip_ids=("a", "b", "c")):
    def script(call):
        if call.stage == "colorist-base":
            return [FakeStep("grade_preview", {"still": "a-0", "color": {"exposure": 5}}),
                    *submit({"clips": [{"clip": c, "color": {"exposure": 5}, "reason": "lift"} for c in clip_ids]})]
        look = lambda name, sat: {"name": name, "tags": ["test"], "colour": {"eq": {"saturation": sat}}}  # noqa: E731
        return [FakeStep("look_preview", {"still": "still-a", "look": look("warm-test", 1.2)}),
                *submit({"options": [{"look": look("warm-test", 1.2), "reason": "warm"},
                                     {"look": look("flat-test", 0.8), "reason": "flat"},
                                     {"look": look("punchy-test", 1.5), "reason": "punchy"}], "recommended": 0})]
    return script


def cameraman_script():
    def script(call):
        clips = [b for b in call.content if isinstance(b, str) and "stitched_track" in b]
        assert clips, "the cameraman gets the stitched track"
        ids, ins = ["a", "b", "c"], [4.0, 6.5, 9.0]
        return [FakeStep("stitched_view", {"clip": "a", "t": 4.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}),
                FakeStep("track_query", {"clip": "a"}),
                *submit({"clips": [{"clip": c, "keyframes": [{"t": t, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}],
                                    "smoothing_s": 0.0, "subjects": [1], "reason": "hold"}
                                   for c, t in zip(ids, ins)]})]
    return script


def qa_pass():
    return submit({"passed": True, "issues": [], "notes": "fine"})


def agents(project: Project, cfg: Config, qa=None, director=None) -> FakeRunner:
    qa_scripts = list(qa or [lambda call: qa_pass()])

    def scripted_qa(call):
        if call.stage == "asset-review":
            return submit({"passed": False,
                           "reason": "Fixture-only legacy look path; reusable publication is covered by asset tests."})
        script = qa_scripts.pop(0) if len(qa_scripts) > 1 else qa_scripts[0]
        return script(call) if callable(script) else script

    return FakeRunner({"scout": [scout_script(project)],
                       "director": [director or director_script(project, cfg)],
                       "colorist": [colorist_script()], "cameraman": [cameraman_script()],
                       "qa": [scripted_qa]})
