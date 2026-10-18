from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from media import SID, equirect_clip, needs_ffmpeg, new_project, write_telemetry

from editz.signals import (
    appeal, frame_series, frame_stats, haversine_m, load_telemetry, n_seconds, parse_metadata, per_second,
)
from editz.telemetry import SCHEMAS


def test_per_second_reductions():
    t = np.array([0.1, 0.5, 1.2, 2.9, 3.5, -0.2])
    v = np.array([3.0, 4.0, 2.0, 5.0, 9.0, 100.0])
    assert per_second(t, v, 3, "max").tolist() == [4.0, 2.0, 5.0]
    assert per_second(t, v, 3, "mean").tolist() == [3.5, 2.0, 5.0]
    assert per_second(t, v, 3, "rms")[0] == pytest.approx(np.sqrt(12.5))
    assert per_second(np.array([]), np.array([]), 2, "rms").tolist() == [0.0, 0.0]
    assert (n_seconds(12.0), n_seconds(12.2), n_seconds(0.3)) == (12, 13, 1)


def test_haversine_one_degree_latitude():
    assert haversine_m(0.0, 0.0, 1.0, 0.0) == pytest.approx(111_195, rel=1e-3)


def _tel(tmp_path: Path, **kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project = new_project(tmp_path)
    write_telemetry(project, **kw)
    return load_telemetry(project.telemetry_dir / SID, 12.0)


def test_load_telemetry_camera_clock(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0)
    assert len(tel.gyro_rms) == 12
    assert tel.gyro_rms[9] > 3.0 > 0.2 > tel.gyro_rms[3]  # the burst is at 9-10 s
    assert tel.gyro_var > 0.5
    assert tel.median_speed == pytest.approx(5.0, rel=0.02)
    assert tel.speed[5] == pytest.approx(5.0, rel=0.05)
    assert tel.fix == pytest.approx((27.7172, 85.3240))
    assert tel.utc_mid is None
    assert not any(n.startswith("gyro") for n in tel.notes)  # X5: verified units, nothing inferred


def test_utc_gps_gives_time_and_median_speed_but_no_placed_speed(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0, gps_epoch_ms=1_791_800_000_000)
    assert tel.speed is None and tel.median_speed == pytest.approx(5.0, rel=0.02)
    assert tel.utc_mid == pytest.approx(1_791_800_006.0, abs=0.1)
    assert any("UTC" in n for n in tel.notes)
    assert tel.gyro_rms is not None  # gyro stays aligned


def test_pre_roll_and_late_start_keep_video_time(tmp_path: Path):
    for gyro_from in (-2.0, 0.5):  # gyro recorded 2 s before the video starts / starting 0.5 s after it
        tel = _tel(tmp_path / str(gyro_from), gyro_from_s=gyro_from)
        assert tel.gyro_rms[9] > 3.0 > 0.3 > tel.gyro_rms[8]  # the burst is still at 9-10 s


def test_delayed_gps_fix_is_not_shifted_to_zero(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0, gps_from_s=3.0)
    assert tel.speed[:2].tolist() == [0.0, 0.0]
    assert tel.speed[5] == pytest.approx(5.0, rel=0.05)


def test_other_camera_falls_back_to_documented_units_and_cadence(tmp_path: Path):
    # Not an X5: the headers' "ms" first_timestamp doesn't fit the (us) gyro clock, gyro unit from cadence.
    tel = _tel(tmp_path, camera="Insta360 X4")
    assert tel.gyro_rms[9] > 3.0
    assert "gyro: unit is undocumented; us inferred from sample cadence" in tel.notes
    assert any("only fits the gyro clock as us" in n for n in tel.notes)


def test_real_x5_layout_with_pre_roll(tmp_path: Path):
    # The verified X5 file: gyro starts 0.209 s before first_timestamp, all on one us clock.
    tel = _tel(tmp_path, gyro_from_s=-0.209, origin_us=2_033_409)
    assert len(tel.gyro_rms) == 12 and tel.gyro_rms[9] > 3.0 > 0.3 > tel.gyro_rms[8]


def test_unaligned_telemetry_drops_per_second_signals(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0, first_timestamp=99_999_999_999)
    assert tel.gyro_rms is None and tel.speed is None
    assert tel.gyro_var > 0.5 and tel.median_speed == pytest.approx(5.0, rel=0.02)  # still fine for the type
    assert any("unaligned" in n for n in tel.notes)


def test_load_telemetry_degrades_gracefully(tmp_path: Path):
    project = new_project(tmp_path)
    assert load_telemetry(project.telemetry_dir / SID, 12.0).gyro_rms is None  # no telemetry at all
    write_telemetry(project, speed_mps=None, burst=None)
    tel = load_telemetry(project.telemetry_dir / SID, 12.0)
    assert tel.speed is None and tel.fix is None and tel.utc_mid is None
    assert tel.gyro_var < 0.1


def test_load_telemetry_converts_degrees_per_second(tmp_path: Path):
    project = new_project(tmp_path)
    write_telemetry(project, burst=(0.0, 12.0), burst_rad_s=200.0)  # "200" only makes sense in deg/s
    tel = load_telemetry(project.telemetry_dir / SID, 12.0)
    assert tel.gyro_rms.max() < 5.0


def test_southern_western_hemisphere_signs(tmp_path: Path):
    project = new_project(tmp_path)
    out = write_telemetry(project, latlon=(33.87, 151.21))
    t = pq.read_table(out / "gps.parquet").to_pydict()
    t["north_south"] = ["S"] * len(t["timestamp"])
    t["east_west"] = ["W"] * len(t["timestamp"])
    pq.write_table(pa.table(t, schema=SCHEMAS["gps"]), out / "gps.parquet")
    assert load_telemetry(out, 12.0).fix == pytest.approx((-33.87, -151.21))


def test_parse_metadata():
    text = ("frame:0    pts:0       pts_time:0\nlavfi.scd.score=0.000\nlavfi.signalstats.YAVG=43\n"
            "lavfi.signalstats.HUEAVG=180\nframe:1    pts:1024    pts_time:0.2\nlavfi.scd.score=32.2\n")
    assert parse_metadata(text) == [{"t": 0.0, "score": 0.0, "yavg": 43.0}, {"t": 0.2, "score": 32.2}]


def test_appeal_prefers_well_exposed_colourful_frames():
    assert appeal(115, 30, 200, 60) > 0.8
    assert appeal(43, 43, 43, 0) < 0.2  # flat dark grey
    assert 0.0 <= appeal(255, 255, 255, 0) <= 0.1


@needs_ffmpeg
def test_frame_stats_on_synthetic_clip(tmp_path: Path):
    clip = equirect_clip(tmp_path / "eq.mp4")
    cache = tmp_path / "stats.json"
    frames = frame_stats(clip, 5.0, cache)
    assert len(frames) == 60 and cache.exists()
    s = frame_series(frames, 12, scene_full=25.0)
    assert s.scene[4] == 1.0 and s.scene[8] > 0.5  # hard cuts at 4 s and 8 s
    assert s.scene[2] == 0.0 and s.scene[10] == 0.0
    assert s.look[5] > s.look[1] + 0.3 and s.look[5] > s.look[10] + 0.3  # the colourful middle shot looks best
    assert frame_stats(clip, 5.0, cache, run=lambda c, t: (1, "", "must not run")) == frames  # cached


def test_non_finite_samples_are_ignored_with_a_note():
    from editz.signals import frame_series, parse_metadata, per_second
    notes: list[str] = []
    out = per_second(np.array([0.1, 0.5, 1.2, np.nan]), np.array([1.0, np.nan, 2.0, 5.0]), 2, "max", notes, "gyro")
    assert out.tolist() == [1.0, 2.0] and notes == ["gyro: 2 non-finite sample(s) ignored"]
    text = "frame:0 pts:0 pts_time:0\nlavfi.scd.score=nan\nlavfi.signalstats.YAVG=100\n" \
           "frame:1 pts:1 pts_time:1\nlavfi.scd.score=12\n"
    frames = parse_metadata(text)
    assert "score" not in frames[0] and frames[0]["yavg"] == 100 and frames[1]["score"] == 12
    fs = frame_series(frames, 2, 25.0)
    assert np.isfinite(fs.scene).all() and fs.scene[1] == pytest.approx(0.48) and "non-finite" in fs.notes[0]
