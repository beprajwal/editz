"""Tier 2 host runner (spec §11.3–11.4) against a stand-in sandbox: job layout, output checks, failures, G7, cache.

The stand-in is test code that plays fxhost's part on the job folder; no processor code runs here."""
import json
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from editz.config import FxConfig
from editz.tier2.runner import (FxJob, Tier2Failure, cache_key, frames_sha256, record_attempt, render_video,
                                run_checked, run_once, scrub)

CODE = b"import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    return 255 - frames\n"
TCODE = b"import numpy as np\nAPI = 1\ndef transition(a, b, ctx):\n    return b\n"
FX = FxConfig(chunk_frames=4, timeout_s=30)


def _frames(n=10, h=6, w=4, seed=0):
    return np.random.default_rng(seed).integers(0, 256, (n, h, w, 3), dtype=np.uint8)


def _job(cmd):
    src = next(a for a in cmd if a.endswith("target=/in,readonly")).split(",")[1].split("=", 1)[1]
    return Path(src).parent


class Fake:
    """Plays the container: reads /in/job.json and writes /out per `mode`."""

    def __init__(self, mode="invert", code=0, ms=2.5):
        self.mode, self.code, self.ms, self.calls, self.jobs = mode, code, ms, [], []

    def __call__(self, cmd, timeout):
        self.calls.append(cmd)
        job = _job(cmd)
        spec = json.loads((job / "in" / "job.json").read_text())
        self.jobs.append(spec)
        out = Path(next(a for a in cmd if a.endswith("target=/out")).split(",")[1].split("=", 1)[1])
        if self.mode == "timeout":
            return 124, "", "timed out"
        if self.mode == "oom-kill":
            return 137, "", ""
        if self.mode == "raise":
            (out / "result.json").write_text(json.dumps({
                "ok": False, "error_class": "exception", "message": f"ZeroDivisionError at {job}/in/x",
                "traceback_tail": ['  File "/code/processor.py", line 3, in process', f"leak {Path.home()}/secret"]}))
            return 1, "", ""
        for i, name in enumerate(spec["chunks"]):
            a = np.load(job / "in" / name, allow_pickle=False)
            if spec["kind"] == "transition":
                data = np.load(job / "in" / spec["b_chunks"][i], allow_pickle=False)
            else:
                data = 255 - a
            if self.mode == "shape" and i == 1:
                data = data[:, :-1]
            if self.mode == "dtype":
                data = data.astype(np.float32)
            if self.mode == "random":
                data = np.full(a.shape, np.random.default_rng().integers(0, 256), dtype=np.uint8)
            if self.mode == "missing" and i == 1:
                continue
            np.save(out / name, data, allow_pickle=False)
        if self.mode == "extra":
            (out / "stolen.txt").write_text("x")
        if self.mode == "big":
            (out / "f0000.npy").write_bytes(b"\x00" * (10 << 20))
        if self.mode == "symlink":
            (out / "f0000.npy").unlink()
            (out / "f0000.npy").symlink_to("/etc/hosts")
        frames = spec["frames"] - (1 if self.mode == "short" else 0)
        ms = "nan" if self.mode == "badms" else self.ms(spec["size"]) if callable(self.ms) else self.ms
        (out / "result.json").write_text(json.dumps({"ok": True, "frames": frames, "chunks": len(spec["chunks"]),
                                                     "ms_per_frame": ms, "log": "hi"}))
        return self.code, "", ""


def _spec(kind="effect", code=CODE, **kw):
    return FxJob(kind=kind, code=code, params={"strength": 0.5}, fps=Fraction(30), **kw)


def test_effect_round_trip_in_chunks(tmp_path):
    a = _frames()
    fake = Fake()
    result = run_once(_spec(seed=7, beats=(0.5, 1.0), clip_start_s=1.25), a, fx=FX, cli="docker", run=fake,
                      root=tmp_path)
    assert np.array_equal(result.frames, 255 - a)
    assert result.sha256 == frames_sha256(255 - a) and result.ms_per_frame == 2.5 and result.log == "hi"
    job = fake.jobs[0]
    assert job["chunks"] == ["f0000.npy", "f0001.npy", "f0002.npy"] and "b_chunks" not in job
    assert job["size"] == [4, 6] and job["frames"] == 10 and job["fps"] == "30/1" and job["seed"] == 7
    assert job["beats"] == [0.5, 1.0] and job["clip_start_s"] == 1.25 and job["params"] == {"strength": 0.5}
    cmd = fake.calls[0]
    assert cmd[-4:] == ["editz-fx:1", "run", "--job", "/in/job.json"]
    assert "type=bind,source=" in " ".join(cmd) and any(a.endswith("target=/code,readonly") for a in cmd)
    assert list(tmp_path.iterdir()) == []  # job folder removed


def test_transition_sends_both_inputs(tmp_path):
    a, b = _frames(seed=1), _frames(seed=2)
    fake = Fake()
    result = run_once(_spec("transition", TCODE), a, b, fx=FX, cli="container", run=fake, root=tmp_path)
    assert np.array_equal(result.frames, b)
    assert fake.jobs[0]["b_chunks"] == ["b0000.npy", "b0001.npy", "b0002.npy"]
    with pytest.raises(ValueError):
        run_once(_spec("transition", TCODE), a, fx=FX, cli="docker", run=fake, root=tmp_path)
    with pytest.raises(ValueError):
        run_once(_spec(), a, b, fx=FX, cli="docker", run=fake, root=tmp_path)


def test_static_check_runs_before_any_container(tmp_path):
    fake = Fake()
    with pytest.raises(Tier2Failure) as e:
        run_once(_spec(code=b"import os\nAPI = 1\ndef process(f, c):\n    return f\n"), _frames(), fx=FX,
                 cli="docker", run=fake, root=tmp_path)
    assert e.value.result()["gate"] == "G0" and e.value.error_class == "ast" and fake.calls == []


@pytest.mark.parametrize("mode,gate,error_class,text", [
    ("timeout", "G1", "timeout", "wall-clock"),
    ("oom-kill", "G1", "oom", "out of memory"),
    ("raise", "G1", "exception", "ZeroDivisionError"),
    ("shape", "G2", "contract", "expected uint8"),
    ("dtype", "G2", "contract", "expected uint8"),
    ("missing", "G2", "contract", "missing"),
    ("extra", "G2", "contract", "unexpected files"),
    ("big", "G2", "contract", "larger than twice"),
    ("symlink", "G2", "contract", "missing"),
    ("short", "G2", "contract", "processed 9 of 10"),
    ("badms", "G1", "contract", "ms_per_frame"),
])
def test_failures_are_structured(tmp_path, mode, gate, error_class, text):
    with pytest.raises(Tier2Failure) as e:
        run_once(_spec(), _frames(), fx=FX, cli="docker", run=Fake(mode), root=tmp_path)
    result = e.value.result()
    assert (result["gate"], result["error_class"]) == (gate, error_class), result
    assert text in result["message"]
    assert set(result) == {"gate", "error_class", "message", "traceback_tail"}
    assert len(result["message"]) <= 600 and len(result["traceback_tail"]) <= 20


def test_failure_messages_are_scrubbed_of_host_paths(tmp_path):
    with pytest.raises(Tier2Failure) as e:
        run_once(_spec(), _frames(), fx=FX, cli="docker", run=Fake("raise"), root=tmp_path)
    text = json.dumps(e.value.result())
    assert str(tmp_path) not in text and str(Path.home()) not in text
    assert "<job>/in/x" in e.value.message
    assert "/code/processor.py" in text and "~/secret" in text  # container paths stay: they help the agent and reveal nothing


def test_scrub_keeps_container_paths_and_cuts_host_ones():
    assert scrub("/code/processor.py line 3") == "/code/processor.py line 3"
    assert scrub("bind source /var/lib/x/job-1/in missing") == "bind source in missing"
    assert scrub("x" * 700).endswith("...") and len(scrub("x" * 700)) == 600


def test_double_run_gate(tmp_path):
    fake = Fake()
    result = run_checked(_spec(), _frames(), fx=FX, cli="docker", run=fake, root=tmp_path)
    assert result.runs == 2 and len(fake.calls) == 2
    assert fake.calls[0][fake.calls[0].index("--name") + 1] != fake.calls[1][fake.calls[1].index("--name") + 1]
    with pytest.raises(Tier2Failure) as e:
        run_checked(_spec(), _frames(), fx=FX, cli="docker", run=Fake("random"), root=tmp_path)
    assert e.value.result()["gate"] == "G7" and e.value.error_class == "nondeterministic"
    assert "ctx.rng" in e.value.message


def test_bad_inputs_are_refused(tmp_path):
    with pytest.raises(ValueError):
        run_once(_spec(), _frames().astype(np.float32), fx=FX, cli="docker", run=Fake(), root=tmp_path)
    with pytest.raises(ValueError):
        FxJob(kind="look", code=CODE, params={}, fps=Fraction(30))


def test_render_video_round_trip_and_cache(tmp_path):
    from editz.raster import ffmpeg_argv, run_bytes
    clip = tmp_path / "in.mp4"
    code, _, err = run_bytes(ffmpeg_argv("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=30:duration=0.5", "-c:v",
                                         "libx264", "-pix_fmt", "yuv420p", str(clip)), 60)
    assert code == 0, err
    fake = Fake()
    out = tmp_path / "out.mp4"
    stats = render_video(_spec(), [clip], out, width=32, height=48, frames=12, fx=FX, cli="docker",
                         asset_sha256="a" * 64, cache_dir=tmp_path / "cache", run=fake, root=tmp_path / "jobs")
    assert not stats["cached"] and stats["runs"] == 2 and out.stat().st_size > 0
    from editz.fx.render import probe_video, settings
    probe = probe_video(out, settings())
    assert (probe["width"], probe["height"], int(probe["nb_read_frames"]), probe["pix_fmt"]) == (32, 48, 12, "yuv420p")
    again = tmp_path / "again.mp4"
    stats2 = render_video(_spec(), [clip], again, width=32, height=48, frames=12, fx=FX, cli="docker",
                          asset_sha256="a" * 64, cache_dir=tmp_path / "cache", run=fake, root=tmp_path / "jobs")
    assert stats2 == {"cached": True, "key": stats["key"]} and again.read_bytes() == out.read_bytes()
    assert len(fake.calls) == 2  # the cached render ran no container
    other = cache_key("b" * 64, {"strength": 0.5}, [clip])
    assert other != cache_key("a" * 64, {"strength": 0.5}, [clip]) != cache_key("a" * 64, {"strength": 0.6}, [clip])


def test_record_attempt_appends_bounded(tmp_path):
    path = tmp_path / "lib" / "attempts.jsonl"
    record_attempt(path, {"gate": "G7", "error_class": "nondeterministic"})
    record_attempt(path, {"gate": "G1"}, max_bytes=10)  # over the cap: dropped, never truncating the log
    lines = path.read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["gate"] == "G7"
    link = tmp_path / "link.jsonl"
    link.symlink_to(path)
    with pytest.raises(OSError):
        record_attempt(link, {"gate": "G0"})


def test_render_cache_is_capped_least_recently_used_first(tmp_path):
    import os
    import time
    from editz.tier2.runner import prune_cache
    cache = tmp_path / "cache"
    cache.mkdir()
    for i, age in enumerate((300, 200, 100)):
        path = cache / f"{i}.mp4"
        path.write_bytes(b"x" * 1000)
        os.utime(path, (time.time() - age, time.time() - age))
    stale = cache / ".k.tmp"
    stale.write_bytes(b"x")
    os.utime(stale, (time.time() - 7200, time.time() - 7200))
    removed = prune_cache(cache, 2000, keep=cache / "2.mp4")
    assert sorted(p.name for p in cache.iterdir()) == ["1.mp4", "2.mp4"] and stale in removed
    prune_cache(cache, 0, keep=cache / "2.mp4")
    assert [p.name for p in cache.iterdir()] == ["2.mp4"]  # the render just written always stays


def test_failed_render_leaves_no_job_folder(tmp_path):
    with pytest.raises(Tier2Failure):
        run_once(_spec(), _frames(), fx=FX, cli="docker", run=Fake("raise"), root=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_stale_job_folders_are_swept(tmp_path):
    import os
    import time
    from editz.tier2.sandbox import new_job_dir
    old = tmp_path / "job-old"
    (old / "in").mkdir(parents=True)
    (old / "in" / "f0000.npy").write_bytes(b"x" * 100)
    os.utime(old, (time.time() - 7 * 3600, time.time() - 7 * 3600))
    recent = new_job_dir(tmp_path)
    assert not old.exists() and recent.exists()
    assert new_job_dir(tmp_path).exists() and recent.exists()  # live jobs are never swept
