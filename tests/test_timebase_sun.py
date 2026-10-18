from datetime import UTC, datetime

import numpy as np
import pytest

from editz.sun import sun_elevation
from editz.timebase import cadence_unit, is_epoch, origin_seconds, stream_clock, to_seconds


def test_documented_unit_wins_and_is_never_replaced_by_coverage():
    # A 2-hour recording with only its first minute of ms GPS: still ms (reviewer regression B2).
    assert stream_clock(np.array([0, 60_000]), "ms", "gps").unit == "ms"
    c = stream_clock(np.array([0, 1, 2, 3]), "ms", "exposure")  # cadence says s: flagged, not obeyed
    assert (c.unit, c.how) == ("ms", "declared") and "keeping the documented ms" in c.warning


def test_cadence_resolves_undocumented_or_contradictory_units():
    gyro_us = np.arange(0, 2_000_000, 1000)  # 1 kHz in microseconds
    assert stream_clock(gyro_us, "undocumented", "gyro").unit == "us"
    assert stream_clock(np.arange(0, 10_000, 100), "ms|s", "gps").unit == "ms"  # 10 Hz in ms
    assert stream_clock(np.arange(0, 60, 1), "ms|s", "gps").unit == "s"  # 1 Hz in s
    unknown = stream_clock(np.array([0, 5]), "ms|s", "gps")  # too sparse to tell
    assert unknown.unit is None and "not used" in unknown.warning
    assert cadence_unit(np.array([0, 1000]), (100, 5000)) is None


def test_late_samples_keep_their_offset_from_video_start():
    # Video starts at 5e6 us; the stream's first sample arrives 0.1 s later (reviewer regression B1).
    assert to_seconds(np.array([5_100_000, 6_100_000, 7_100_000]), "us", 5.0).tolist() == pytest.approx([0.1, 1.1, 2.1])


def test_origin_is_ms_and_validated_against_the_gyro_clock():
    gyro_s = np.array([4.0, 5.0, 16.0])  # 1 s pre-roll before the video starts at 5.0 s
    assert origin_seconds(5_000, "ms", gyro_s) == (5.0, None)
    assert origin_seconds(5_000, "ms", gyro_s + 20) == (5.0, None)  # gyro starts 15 s late: still aligned
    origin, warning = origin_seconds(5_000_000, "ms", gyro_s)  # only fits as us
    assert origin == pytest.approx(5.0) and "as us" in warning
    assert origin_seconds(99_000_000, "ms", gyro_s)[0] is None  # fits nowhere: unaligned
    assert origin_seconds(None, "ms", gyro_s)[0] is None
    assert origin_seconds(5_000, "ms", None) == (5.0, None)  # no gyro to check against


def test_is_epoch():
    assert is_epoch(np.array([1_792_000_000.0]))
    assert not is_epoch(np.array([5.0, 6.0])) and not is_epoch(np.array([]))


@pytest.mark.parametrize(("lat", "lon", "when", "expected"), [
    (27.7172, 85.3240, datetime(2026, 10, 12, 11, 45, tzinfo=UTC), 0.94),  # Kathmandu, sunset
    (27.7172, 85.3240, datetime(2026, 10, 12, 6, 15, tzinfo=UTC), 54.79),
    (51.5, -0.12, datetime(2026, 6, 21, 12, 0, tzinfo=UTC), 61.93),  # London, solstice noon
    (-33.87, 151.21, datetime(2026, 1, 5, 8, 30, tzinfo=UTC), 6.64),  # Sydney, evening
])
def test_sun_elevation_matches_astral(lat, lon, when, expected):
    assert sun_elevation(lat, lon, when) == pytest.approx(expected, abs=0.05)


def test_sun_elevation_needs_tz():
    with pytest.raises(ValueError):
        sun_elevation(0, 0, datetime(2026, 1, 1))
