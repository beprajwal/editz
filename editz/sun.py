"""Solar elevation (degrees above the horizon, no refraction) from latitude, longitude and UTC time.

The low-precision almanac formulas (Astronomical Almanac, about 0.01 degrees for 1950-2050): plenty
for a golden-hour flag. Checked against `astral` 3.2 at the values in tests/test_sun.py.
"""
import math
from datetime import UTC, datetime


def sun_elevation(lat: float, lon: float, when: datetime) -> float:
    if when.tzinfo is None:
        raise ValueError("when must be timezone-aware")
    jd = when.astimezone(UTC).timestamp() / 86400.0 + 2440587.5
    d = jd - 2451545.0
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    ecl_lon = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * d)
    ra = math.atan2(math.cos(eps) * math.sin(ecl_lon), math.cos(ecl_lon))
    dec = math.asin(math.sin(eps) * math.sin(ecl_lon))
    gmst_deg = (280.46061837 + 360.98564736629 * d) % 360
    hour_angle = math.radians(gmst_deg + lon) - ra
    phi = math.radians(lat)
    sin_el = math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(hour_angle)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el))))
