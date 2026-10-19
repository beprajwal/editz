import struct
from pathlib import Path

import pytest
from media import SID, click_track, equirect_clip, needs_ffmpeg, peaky_track
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.compose import run_compose
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, PlatformConfig, ReframeConfig, SafeZone
from editz.export import ExportError, atoms, export_cmd, faststart, gop, out_fps, run_export, video_filter
from editz.mediainfo import count_frames, ffprobe_json
from editz.reframe import run_reframe

KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]
ZONE = SafeZone(top=0.1, bottom=0.1, left=0.1, right=0.1)


def test_atoms_and_faststart(tmp_path: Path):
    def box(kind: bytes, payload: bytes = b"") -> bytes:
        return struct.pack(">I4s", 8 + len(payload), kind) + payload

    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    good.write_bytes(box(b"ftyp", b"isom") + box(b"moov", b"x" * 20) + box(b"mdat", b"y" * 50))
    bad.write_bytes(box(b"ftyp", b"isom") + box(b"mdat", b"y" * 50) + box(b"moov", b"x" * 20))
    assert atoms(good) == ["ftyp", "moov", "mdat"] and faststart(good) and not faststart(bad)
    big = tmp_path / "big.mp4"  # a 64-bit size box
    big.write_bytes(box(b"ftyp") + struct.pack(">I4sQ", 1, b"mdat", 16 + 4) + b"zzzz" + box(b"moov"))
    assert atoms(big) == ["ftyp", "mdat", "moov"]


def test_export_command():
    p = PlatformConfig(safe_zone=ZONE)
    assert gop(p, 30) == 15 and gop(p, 25) == 12 and gop(PlatformConfig(safe_zone=ZONE, gop_s=2), 25) == 50
    full = (1080, 1920)
    assert video_filter(full, 30, p, full) == "format=yuv420p"  # fps "source": never re-timed
    assert video_filter((216, 384), 25, p, full) == "scale=1080:1920:flags=lanczos,setsar=1,format=yuv420p"
    thirty = PlatformConfig(safe_zone=ZONE, fps=30)  # an explicit rate converts (25 -> 30 repeats frames)
    assert video_filter(full, 25, thirty, full) == "fps=30,format=yuv420p"
    assert out_fps(p, 25) == 25 and out_fps(thirty, 25) == 30
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, full, 30, None, full)
    for pair in (("-profile:v", "high"), ("-level:v", "4.1"), ("-b:v", "12000k"), ("-maxrate", "18000k"),
                 ("-bufsize", "24000k"), ("-g", "15"), ("-bf", "2"), ("-c:a", "copy"),
                 ("-movflags", "+faststart")):
        assert cmd[cmd.index(pair[0]) + 1] == pair[1], pair
    assert "0:a:0" in cmd  # the draft's own (already normalised) music
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, full, 30, Path("a.m4a"), full)
    assert cmd[cmd.index("-i", cmd.index("-i") + 1) + 1] == "a.m4a" and "1:a:0" in cmd


def _drafted(tmp_path: Path, fps: int | str = 30, peaky: bool = False, **cfg_over) -> tuple:
    cfg = Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                   fonts_dir=tmp_path / "fonts"),
                 reframe=ReframeConfig(interp="line", preset="ultrafast"),
                 placement=PlacementConfig(analysis_width=108), **cfg_over)
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}],
                     fps=fps)
    (tmp_path / "music").mkdir(exist_ok=True)
    if peaky:
        peaky_track(tmp_path / "music" / "peaky.wav", seconds=16)
        plan["music"]["track"] = "peaky.wav"
    else:
        click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
        plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    run_reframe(project, 1, cfg)
    run_compose(project, 1, cfg, allow_off_beat=peaky)
    return project, cfg


@needs_ffmpeg
def test_export_all_three_platforms(tmp_path: Path):
    project, cfg = _drafted(tmp_path)
    result = run_export(project, 1, cfg)
    gen = Path(result["dir"])
    assert sorted(p.name for p in gen.iterdir() if not p.name.startswith(".")) == [
        "audio_cue.txt", "export.json", "reels.mp4", "reels_silent.mp4", "shorts.mp4", "shorts_silent.mp4",
        "tiktok.mp4", "tiktok_silent.mp4"]
    for name in ("reels", "shorts", "tiktok"):
        checks = result["platforms"][name]["checks"]
        assert all(c["ok"] for c in checks["file"].values()) and all(c["ok"] for c in checks["silent"].values())
        assert checks["file"]["loudness"]["got"] == pytest.approx(-14.0, abs=1.0)
        assert count_frames(gen / f"{name}.mp4") == 120 == count_frames(gen / f"{name}_silent.mp4")
    video = next(s for s in ffprobe_json(gen / "reels.mp4")["streams"] if s["codec_type"] == "video")
    assert (video["profile"], video["level"], video["avg_frame_rate"], video["pix_fmt"]) == ("High", 41, "30/1",
                                                                                           "yuv420p")
    cue = (gen / "audio_cue.txt").read_text()
    assert "track: click" in cue and "start: 0.000 s into the track" in cue and "length: 4.000 s" in cue
    again = run_export(project, 1, cfg)
    assert again["cached"] and again["dir"] == result["dir"]


@needs_ffmpeg
def test_peaky_music_meets_the_true_peak_ceiling_on_every_preset(tmp_path: Path):
    """Issue #53: reels/tiktok (AAC 192k) failed at +0.1 dBTP while shorts (384k) passed, from the same draft."""
    project, cfg = _drafted(tmp_path, peaky=True)
    result = run_export(project, 1, cfg)
    for name in ("reels", "shorts", "tiktok"):
        checks = result["platforms"][name]["checks"]["file"]
        assert checks["true_peak"]["ok"] and checks["true_peak"]["got"] <= -1.0, (name, checks)
        assert result["platforms"][name]["audio"] == {"copied": True}  # the draft already meets it: no transcode
        assert checks["loudness"]["got"] == pytest.approx(-14.0, abs=1.0), name


@needs_ffmpeg
def test_export_defaults_to_the_draft_frame_rate(tmp_path: Path):
    project, cfg = _drafted(tmp_path, fps="source")
    result = run_export(project, 1, cfg, platform="reels")
    gen = Path(result["dir"])
    video = next(s for s in ffprobe_json(gen / "reels.mp4")["streams"] if s["codec_type"] == "video")
    assert video["avg_frame_rate"] == "10/1" and count_frames(gen / "reels.mp4") == 40


@needs_ffmpeg
def test_export_one_custom_platform(tmp_path: Path):
    square = PlatformConfig(safe_zone=ZONE, fps=25, loudness_lufs=-16.0, filename="vertical-25")
    project, cfg = _drafted(tmp_path, platforms={"custom": square}, output=OutputConfig(sizes={"9:16": "720x1280"}))
    result = run_export(project, 1, cfg, platform="custom")
    (entry,) = result["platforms"].values()
    gen = Path(result["dir"])
    assert entry["file"] == "vertical-25.mp4" and count_frames(gen / "vertical-25.mp4") == 100
    assert entry["checks"]["file"]["loudness"]["got"] == pytest.approx(-16.0, abs=1.0)
    assert entry["checks"]["file"]["size"]["got"] == "720x1280"


@needs_ffmpeg
def test_export_refuses_a_draft_over_the_cap(tmp_path: Path):
    project, cfg = _drafted(tmp_path, platforms={"tiktok": {"max_duration_s": 3.0}})
    with pytest.raises(ExportError, match=r"longer than the cap of tiktok \(3s\)"):
        run_export(project, 1, cfg)
    assert run_export(project, 1, cfg, platforms="reels,shorts")["platforms"].keys() == {"reels", "shorts"}


def test_export_needs_a_draft(tmp_path: Path):
    project = project_with_probe(tmp_path)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}]), camera_dict({"a": KF}))
    with pytest.raises(ExportError, match="no draft"):
        run_export(project, 1, Config())


@needs_ffmpeg
@pytest.mark.parametrize(("rate", "frames"), [("30000/1001", 105), ("24000/1001", 105), ("25", 88), ("30000/1001", 60)])
def test_odd_frame_rates_and_lengths_export_cleanly(tmp_path: Path, rate: str, frames: int):
    """Exact rates, lengths that aren't a multiple of 0.1 s (loudnorm pads audio to 100 ms: it must be trimmed),
    all three platforms, every frame kept."""
    from fractions import Fraction

    from reelfix import _ffmpeg
    exact = Fraction(rate)
    clip = tmp_path / "src.mp4"
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=480x240:r={rate}:d={float((frames + 30) / exact):.4f}", "-pix_fmt",
            "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(clip))
    cfg = Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                   fonts_dir=tmp_path / "fonts"),
                 output=OutputConfig(sizes={"9:16": "216x384"}), reframe=ReframeConfig(interp="line", preset="ultrafast"))
    project = project_with_probe(tmp_path, fps=float(exact), duration_s=float((frames + 30) / exact))
    frames_entry(project, KEY_A, clip, [(0, frames + 20)])
    (tmp_path / "music").mkdir()
    click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, frames]}])
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF}))
    (rc,) = run_reframe(project, 1, cfg)
    video = lambda p, key="avg_frame_rate": next(  # noqa: E731
        s for s in ffprobe_json(p)["streams"] if s["codec_type"] == "video")[key]
    assert Fraction(video(rc.file)) == exact and count_frames(rc.file) == frames
    report = run_compose(project, 1, cfg)
    draft = Path(report["draft"])
    seconds = float(frames / exact)
    assert report["fps_exact"] == (f"{exact.numerator}/{exact.denominator}" if exact.denominator != 1 else str(exact))
    assert count_frames(draft) == frames and Fraction(video(draft)) == exact
    info = ffprobe_json(draft)
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert float(audio["duration"]) == pytest.approx(seconds, abs=0.03)  # not padded up to the next 0.1 s
    result = run_export(project, 1, cfg)  # reels, shorts, tiktok
    assert sorted(result["platforms"]) == ["reels", "shorts", "tiktok"]
    for name, entry in result["platforms"].items():
        out = Path(result["dir"]) / entry["file"]
        assert count_frames(out) == frames and Fraction(video(out)) == exact == Fraction(video(out, "r_frame_rate"))
        assert all(c["ok"] for which in ("file", "silent") for c in entry["checks"][which].values()), name
        assert entry["checks"]["file"]["duration"]["got"] == pytest.approx(seconds, abs=1 / float(exact) + 0.03)


@needs_ffmpeg
def test_export_refuses_a_draft_that_no_longer_matches_the_plan(tmp_path: Path):
    import json as _json
    project, cfg = _drafted(tmp_path)
    path = project.root / "reels/1/plan.json"
    plan = _json.loads(path.read_text())
    plan["music"]["start_s"] = 1.0
    path.write_text(_json.dumps(plan))
    with pytest.raises(ExportError, match="changed since the draft was composed; re-run `editz compose"):
        run_export(project, 1, cfg)
    plan["music"]["start_s"] = 0.0
    plan["clips"][0]["frames"] = [0, 10]
    path.write_text(_json.dumps(plan))
    with pytest.raises(ExportError, match="re-run `editz compose"):
        run_export(project, 1, cfg)
    plan["clips"][0]["frames"] = [0, 20]  # back to what the draft was made from
    path.write_text(_json.dumps(plan))
    result = run_export(project, 1, cfg, platform="reels")
    assert "start: 0.000 s into the track" in (Path(result["dir"]) / "audio_cue.txt").read_text()


@needs_ffmpeg
def test_export_checks_the_true_peak(tmp_path: Path):
    from editz.export import check
    project, cfg = _drafted(tmp_path)
    result = run_export(project, 1, cfg, platform="reels")
    assert result["platforms"]["reels"]["checks"]["file"]["true_peak"]["ok"]
    file = Path(result["dir"]) / "reels.mp4"
    tight = PlatformConfig(safe_zone=ZONE, true_peak_db=-9.0, loudness_lufs=-14.0)
    got = check(file, tight, (1080, 1920), 4.0, False, 30)
    assert not got["true_peak"]["ok"] and got["true_peak"]["got"] > -8.5


@needs_ffmpeg
def test_a_preset_with_another_target_or_a_lower_ceiling_gets_its_own_master(tmp_path: Path):
    quiet = PlatformConfig(safe_zone=ZONE, loudness_lufs=-16.0, true_peak_db=-2.0, audio_kbps=128)
    project, cfg = _drafted(tmp_path, peaky=True, platforms={"custom": quiet})
    entry = run_export(project, 1, cfg, platform="custom")["platforms"]["custom"]
    assert entry["audio"]["kbps"] == 128 and "copied" not in entry["audio"]
    got = entry["checks"]["file"]
    assert got["true_peak"]["got"] <= -2.0 and got["loudness"]["got"] == pytest.approx(-16.0, abs=1.0)
