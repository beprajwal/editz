"""Telemetry timestamps -> seconds of video time, with explicit units and explicit alignment.

Units come with provenance from Plan 2a's telemetry stage (parquet `timestamp_unit`/`unit_source`,
summary.json `first_timestamp_unit[_source]`): verified for a known camera (X5: microseconds everywhere),
else what the SDK headers document. Only where the headers are silent (gyro) or contradictory
(gps "ms|s") is the unit inferred, from sample cadence, and only when exactly one unit gives a plausible
rate for that stream; otherwise the stream is not used. Coverage of the clip is never used to pick a
unit (a sparse stream would flip units). A documented or verified unit is never overridden, only flagged.

Video t = 0 is summary.json's `first_timestamp`. It is checked against the gyro clock: it must fall
between 30 s before the first gyro sample and the last one. If it only fits in another unit, that unit is
used with a warning; if it fits in none, the telemetry is **unaligned** and its per-second signals are
dropped. Samples are never re-anchored: pre-roll samples get negative times (and fall outside the clip),
and a stream that starts after t = 0 keeps its offset (a late GPS fix, a gyro that starts late).
"""
from dataclasses import dataclass

import numpy as np

UNITS = {"us": 1e-6, "ms": 1e-3, "s": 1.0}
EXPECTED_HZ = {"gyro": (100.0, 5000.0), "gps": (0.2, 50.0), "exposure": (0.5, 500.0), "timelapse": (0.001, 500.0)}
ORIGIN_SLACK_S = 30.0  # the first gyro sample may come at most this long after video t = 0
EPOCH_RANGE = (1.0e9, 4.0e9)  # 2001-09-09 .. 2096-10-02 in seconds


@dataclass(frozen=True)
class StreamClock:
    unit: str | None  # "us" | "ms" | "s", or None when it can't be told
    how: str  # "verified" | "declared" | "cadence" | "unknown"
    warning: str | None = None


def cadence_unit(ts: np.ndarray, hz: tuple[float, float]) -> str | None:
    """The only unit in which the median sample step gives a rate inside hz, or None."""
    steps = np.diff(np.sort(np.asarray(ts, dtype=np.float64)))
    steps = steps[steps > 0]
    if len(steps) < 2:
        return None
    step = float(np.median(steps))
    fits = [u for u, f in UNITS.items() if hz[0] <= 1 / (step * f) <= hz[1]]
    return fits[0] if len(fits) == 1 else None


def stream_clock(ts: np.ndarray, declared: str, stream: str, verified: bool = False) -> StreamClock:
    """Resolve a stream's timestamp unit from its declared unit ("us", "ms", "ms|s", "undocumented", ...)."""
    choices = [u for u in declared.split("|") if u in UNITS]
    if verified and len(choices) == 1:
        return StreamClock(choices[0], "verified")
    cadence = cadence_unit(ts, EXPECTED_HZ.get(stream, (0.001, 1e6)))
    if len(choices) == 1:
        if cadence is None or cadence == choices[0]:
            return StreamClock(choices[0], "declared")
        return StreamClock(choices[0], "declared",
                           f"{stream}: sample cadence suggests {cadence}; keeping the documented {choices[0]}")
    allowed = choices or list(UNITS)
    if cadence in allowed:
        return StreamClock(cadence, "cadence", f"{stream}: unit is {declared}; {cadence} inferred from sample cadence")
    return StreamClock(None, "unknown", f"{stream}: cannot tell the timestamp unit ({declared}); stream not used")


def origin_seconds(
    first_ts: int | None, first_unit: str, gyro_s: np.ndarray | None
) -> tuple[float | None, str | None]:
    """(video t = 0 on the camera clock in seconds, or None if unaligned; warning)."""
    if first_ts is None:
        return None, "summary.json has no first_timestamp: telemetry unaligned"
    if gyro_s is None or len(gyro_s) == 0:
        return first_ts * UNITS[first_unit], None
    lo, hi = float(gyro_s.min()) - ORIGIN_SLACK_S, float(gyro_s.max())
    for unit in [first_unit] + [u for u in UNITS if u != first_unit]:
        origin = first_ts * UNITS[unit]
        if lo <= origin <= hi:
            warning = None if unit == first_unit else (
                f"first_timestamp only fits the gyro clock as {unit} (metaData.h documents {first_unit})")
            return origin, warning
    return None, "first_timestamp does not fit the gyro clock in any unit: telemetry unaligned"


def to_seconds(ts: np.ndarray, unit: str, origin_s: float) -> np.ndarray:
    """Video-relative seconds; samples before t = 0 come out negative (pre-roll), late samples keep their offset."""
    return np.asarray(ts, dtype=np.float64) * UNITS[unit] - origin_s


def is_epoch(seconds: np.ndarray) -> bool:
    """True when timestamps (already in seconds) read as Unix time, i.e. UTC rather than the camera clock."""
    return len(seconds) > 0 and EPOCH_RANGE[0] <= float(np.median(seconds)) <= EPOCH_RANGE[1]
