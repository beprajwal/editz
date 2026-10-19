"""Capture times and --since/--until ranges (#59). No ffmpeg needed: ffprobe is stood in for."""
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.footage import (Footage, FootageError, TimeRange, capture_time, creation_time, from_filename, in_range,
                           parse_when)


def test_insta360_file_names_carry_the_capture_time():
    assert from_filename("VID_20250712_130512_00_007.insv") == datetime(2025, 7, 12, 13, 5, 12)
    assert from_filename("PRO_VID_20250712_130512_10_007.insv") == datetime(2025, 7, 12, 13, 5, 12)
    assert from_filename("LRV_20250712_130512_01_007.lrv") == datetime(2025, 7, 12, 13, 5, 12)
    assert from_filename("/card/DCIM/vid_20250712_130512_00_001.INSV") == datetime(2025, 7, 12, 13, 5, 12)
    assert from_filename("clip.mp4") is None
    assert from_filename("VID_20251399_250000_00_001.insv") is None  # not a real date


def test_creation_time_tag_is_utc_converted_to_local_time():
    utc = datetime(2025, 7, 12, 11, 0, tzinfo=UTC)
    tags = {"format": {"tags": {"creation_time": "2025-07-12T11:00:00.000000Z"}}}
    assert creation_time(tags) == utc.astimezone().replace(tzinfo=None)
    stream_only = {"format": {}, "streams": [{"tags": {"creation_time": "2025-07-12T11:00:00Z"}}]}
    assert creation_time(stream_only) == utc.astimezone().replace(tzinfo=None)
    assert creation_time({"format": {"tags": {"creation_time": "1970-01-01T00:00:00Z"}}}) is None  # no clock
    assert creation_time({"format": {"tags": {"creation_time": "garbage"}}}) is None
    assert creation_time({}) is None


def test_capture_time_falls_back_from_filename_to_metadata_to_mtime(tmp_path: Path):
    probed = []

    def probe(p):
        probed.append(p.name)
        return {"format": {"tags": {"creation_time": "2025-07-12T11:00:00Z"}}} if p.name == "tagged.mp4" else {}

    named = tmp_path / "VID_20250712_130512_00_007.insv"
    named.write_bytes(b"x")
    c = capture_time(named, probe)
    assert (c.when, c.origin) == (datetime(2025, 7, 12, 13, 5, 12), "filename") and probed == []  # no ffprobe

    tagged = tmp_path / "tagged.mp4"
    tagged.write_bytes(b"x")
    c = capture_time(tagged, probe)
    assert c.origin == "metadata" and c.when == datetime(2025, 7, 12, 11, 0, tzinfo=UTC).astimezone().replace(tzinfo=None)

    plain = tmp_path / "plain.mp4"
    plain.write_bytes(b"x")
    stamp = datetime(2024, 3, 1, 9, 30).timestamp()
    os.utime(plain, (stamp, stamp))
    c = capture_time(plain, probe)
    assert (c.when, c.origin) == (datetime(2024, 3, 1, 9, 30), "mtime")
    assert capture_time(plain, lambda p: None).origin == "mtime"  # ffprobe missing or failing
    assert capture_time(tmp_path / "gone.mp4", probe) is None


def test_parse_when_accepts_dates_and_datetimes():
    assert parse_when("2025-07-12") == (datetime(2025, 7, 12), True)
    assert parse_when("2025-07-12", end=True) == (datetime(2025, 7, 13), False)  # the whole day
    assert parse_when("2025-07-12T13:00") == (datetime(2025, 7, 12, 13, 0), True)
    assert parse_when("2025-07-12 13:00:30", end=True) == (datetime(2025, 7, 12, 13, 0, 30), True)
    with pytest.raises(FootageError, match="not an ISO date"):
        parse_when("yesterday")
    with pytest.raises(FootageError, match="not an ISO date"):
        parse_when("2025-13-01")


def test_date_only_until_includes_that_whole_day():
    day = TimeRange.parse("2025-07-12", "2025-07-12")
    assert datetime(2025, 7, 12, 0, 0) in day and datetime(2025, 7, 12, 23, 59, 59) in day
    assert datetime(2025, 7, 11, 23, 59, 59) not in day and datetime(2025, 7, 13, 0, 0) not in day
    to_the_minute = TimeRange.parse(None, "2025-07-12T13:00")
    assert datetime(2025, 7, 12, 13, 0) in to_the_minute and datetime(2025, 7, 12, 13, 0, 1) not in to_the_minute
    after = TimeRange.parse("2025-07-12T13:00", None)
    assert datetime(2025, 7, 12, 12, 59) not in after and datetime(2030, 1, 1) in after
    with pytest.raises(FootageError, match="before --since"):
        TimeRange.parse("2025-07-13", "2025-07-12T23:00")


def test_in_range_keeps_dated_footage_inside_the_window():
    def f(sid, when):
        return Footage(sid, "video", [f"{sid}.insv"], when, "filename" if when else None, 10.0, 100, 50)

    items = [f("a", datetime(2025, 7, 11, 18)), f("b", datetime(2025, 7, 12, 9)), f("c", datetime(2025, 7, 12, 22)),
             f("d", None)]
    assert [x.id for x in in_range(items, TimeRange())] == ["a", "b", "c", "d"]
    assert [x.id for x in in_range(items, TimeRange.parse("2025-07-12", "2025-07-12"))] == ["b", "c"]
    assert [x.id for x in in_range(items, TimeRange.parse(None, "2025-07-12T10:00"))] == ["a", "b"]
