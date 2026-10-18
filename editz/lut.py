"""Bake a look's colour chain into a 33^3 3D LUT and read/write Adobe .cube files.

The identity CLUT is an exact 33^3 grid laid out like a Hald CLUT (red fastest, then green, then blue) in a
1089x33 16-bit image: row = blue index, column = red + 33 * green. ffmpeg's `haldclutsrc` can't make a 33-point
grid (its cube sizes are level^2: 25, 36, 49, 64), and resampling a 36 or 64 grid down to 33 adds interpolation
error, so the grid is built directly. Applying the baked .cube with `lut3d` reproduces the filter chain to a mean
of <= 1/255 on test images (see tests/test_lut.py).

.cube files follow the Adobe Cube LUT Specification 1.0: TITLE, LUT_3D_SIZE, DOMAIN_MIN/MAX, then N^3 lines of
"R G B" with the red index changing fastest.
"""
import hashlib
import math
from pathlib import Path

import numpy as np

from editz.raster import BytesRunner, filter_rgb, run_bytes

LUT_SIZE = 33


class CubeError(Exception):
    pass


def identity_grid(n: int = LUT_SIZE) -> np.ndarray:
    """(n, n*n, 3) image of grid points in 0..1: pixel (b, r + n*g) holds (r, g, b) / (n - 1)."""
    i = np.arange(n**3)
    rgb = np.stack([i % n, (i // n) % n, i // (n * n)], axis=1) / (n - 1)
    return rgb.reshape(n, n * n, 3)


def bake_table(filters: str, n: int = LUT_SIZE, run: BytesRunner = run_bytes) -> np.ndarray:
    """Run the identity grid through `filters`; return table[b, g, r] = output RGB (0..1)."""
    out = filter_rgb(identity_grid(n), filters, run=run, bits=16)
    return np.clip(out, 0.0, 1.0).reshape(n, n, n, 3)


def cube_text(table: np.ndarray, title: str) -> str:
    n = table.shape[0]
    if table.shape != (n, n, n, 3):
        raise CubeError(f"LUT table must be (n, n, n, 3), got {table.shape}")
    safe_title = title.replace('"', "'").replace("\n", " ")
    lines = [f'TITLE "{safe_title}"', f"LUT_3D_SIZE {n}", "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    flat = table.reshape(-1, 3)  # table[b, g, r] in C order: red changes fastest, as .cube requires
    lines += [f"{r:.6f} {g:.6f} {b:.6f}" for r, g, b in flat]
    return "\n".join(lines) + "\n"


def parse_cube(text: str) -> np.ndarray:
    """Parse a 3D .cube (domain 0..1) into table[b, g, r]. Every malformed input raises CubeError."""
    text = text.removeprefix("\ufeff")
    size = None
    rows: list[tuple[float, float, float]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("TITLE"):
            continue
        key, *rest = line.split()
        try:
            if key == "LUT_3D_SIZE":
                if len(rest) != 1:
                    raise CubeError(f"line {lineno}: LUT_3D_SIZE takes one integer")
                size = int(rest[0])
                if not 2 <= size <= 256:
                    raise CubeError(f"line {lineno}: LUT_3D_SIZE {size} is outside 2..256")
            elif key == "LUT_1D_SIZE":
                raise CubeError("1D LUTs are not supported")
            elif key in ("LUT_1D_INPUT_RANGE", "LUT_3D_INPUT_RANGE"):  # Resolve extension: same meaning as DOMAIN
                if [float(v) for v in rest] != [0.0, 1.0]:
                    raise CubeError(f"line {lineno}: only a 0..1 input range is supported (got {key} {' '.join(rest)})")
            elif key in ("DOMAIN_MIN", "DOMAIN_MAX"):
                want = [0.0] * 3 if key == "DOMAIN_MIN" else [1.0] * 3
                if [float(v) for v in rest] != want:
                    raise CubeError(f"line {lineno}: only the 0..1 domain is supported (got {key} {' '.join(rest)})")
            else:
                if size is None:
                    raise CubeError(f"line {lineno}: data before LUT_3D_SIZE")
                vals = line.split()
                if len(vals) != 3:
                    raise ValueError("expected three values")
                r, g, b = (float(v) for v in vals)
                if not all(math.isfinite(v) for v in (r, g, b)):
                    raise CubeError(f"line {lineno}: non-finite value in {raw!r}")
                rows.append((r, g, b))
        except CubeError:
            raise
        except ValueError as e:
            raise CubeError(f"line {lineno}: cannot parse {raw!r}") from e
    if size is None:
        raise CubeError("missing LUT_3D_SIZE")
    if len(rows) != size**3:
        raise CubeError(f"expected {size ** 3} entries for LUT_3D_SIZE {size}, got {len(rows)}")
    return np.array(rows, dtype=np.float64).reshape(size, size, size, 3)


def read_cube(path: Path) -> np.ndarray:
    try:
        return parse_cube(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise CubeError(f"cannot read {path}: {e}") from e


def table_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Mean absolute difference between two LUT tables, in 0..255 units (inf when sizes differ)."""
    if a.shape != b.shape:
        return math.inf
    return float(np.abs(a - b).mean() * 255.0)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
