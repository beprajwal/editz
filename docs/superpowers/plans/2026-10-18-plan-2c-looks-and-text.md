# Plan 2c: Looks, LUT library, fonts and text previews Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the Colorist and the Director their tools: a `Look` model baked into reusable 33³ `.cube` LUTs (`editz bake-lut`, `editz looks`), `editz grade-preview` and `editz grade` that apply looks (LUT + grain + vignette), a sha256-pinned font library (`editz fonts sync|add|list`), and `editz text-preview`, which renders hook/caption/CTA text through ASS + libass inside the selected platforms' safe zones with a contrast-picked colour and style.

**Architecture:** Everything runs on the Mac and needs only Plan 2a. A look's colour part is one canonical ffmpeg chain (`eq`, `hue`, `colorbalance`, `curves`); `editz/lut.py` runs an exact 33-point identity CLUT image through it and writes an Adobe `.cube`, and `editz/library.py` publishes `.cube` + `.json` pairs with a sha256 commit marker so no half-written pair is ever used. Every application of a look is `lut3d` + `noise` + `vignette` (`editz/grade.py`), so a preview is pixel-identical to the final grade. Text goes through `editz/ass.py` (layout with fontTools metrics, styles, animations) and is rendered by an ffmpeg that has libass (`editz/textpreview.py`); Plan 2d's `compose` reuses `ass.py`, `platforms.py`, `contrast.py` and `libass_ffmpeg()`, so preview == final. All ffmpeg and network calls go through injectable runners; tests use synthetic ffmpeg stills and fonts built with fontTools.

**Tech Stack:** Python 3.12, typer, pydantic v2, numpy 2.5, fontTools 4.67 (validation, `varLib.instancer`, metrics), ffmpeg 9.0.1 (Homebrew: `lut3d`, `eq`, `hue`, `colorbalance`, `curves`, `noise`, `vignette`, `v360`, `drawbox`), Homebrew `ffmpeg-full` 9.0.2 for libass text rendering, google/fonts on GitHub (pinned commit), pytest.

---

**Facts this plan relies on (checked on this Mac on 2026-10-18):**
- **Homebrew's `ffmpeg` 9.0.1 (/opt/homebrew/bin) has no libass and no freetype**: no `ass`, `subtitles` or `drawtext` filter, and its configure line has none of `--enable-libass/libfreetype/libfontconfig`. Homebrew's **keg-only `ffmpeg-full`** (9.0.2; depends on libass, freetype, fontconfig, harfbuzz) provides them at `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg` without replacing the normal ffmpeg. It is not installed on this machine, and PyAV's bundled ffmpeg has no libass either, so **the libass render itself was not run** (see Task 13).
- **LUT round trip** (Task 4): the `.cube` baked from an exact 33³ identity grid, applied with `lut3d`, matches the direct filter chain to a mean of 0.42–0.86/255 (max 3–5) on testsrc2, SMPTE bars, a gradient and uniform noise. Written blue-fastest the same table is off by 31–77/255, so the test proves the red-fastest ordering. `haldclutsrc` is rgb24, red fastest; its cube sizes are level² (no 33).
- **Filter formats**: `eq` only runs on 8-bit YUV (negotiates yuv444p), `hue` up to 10-bit YUV, `colorbalance`/`curves` on 16-bit RGB. ffmpeg's `colorbalance` "midtones" peak at lightness 0.25 and "highlights" start at 0.3.
- **Determinism**: `noise=…:all_seed=N` gives identical frames across runs and thread counts (`c0_seed` alone has no effect); `gradients` with only `seed=` does not (explicit colours + `speed=0` does); fontTools instancing is byte-identical with `recalcTimestamp=False`; `lut3d` + `noise` + `vignette` + libx264 gives identical decoded frames on re-runs.
- **google/fonts** at commit `47d54ca1ebb14fd864695f1d39dc734f39017c33` (main, 2026-10-16): exact folders, files, variable axes and sha256 for all 18 families are in Task 11. Montserrat's and Space Grotesk's variable fonts default to Thin / Light. Permanent Marker is in `apache/`, licensed Apache-2.0. A real `fonts sync` of all 18 families took about a minute (8.6 MB installed).

**How this plan was checked:** on a fresh clone of `main` (Plan 2a merged, 257 passed + 10 skipped), every task below was replayed in order by a script: each "verify it fails" step failed as shown, each "run the tests" step passed with the count shown, and each commit left a clean tree. The suite ends at **378 passed, 12 skipped** (the new skips: the network test and the libass test). The opt-in network test (real `fonts sync`) passed. The end-to-end CLI run in Task 15 was done on synthetic media with the output shown there. Not run: anything with libass (no ffmpeg-full here) and anything with real X5 footage.

**Key decisions:**
1. **ASS via libass for all text** (preview and Plan 2d's compose), not drawtext: animations (pop, slide, typewriter, fade) live in the ASS data, so a still preview and the final video come from the same file and renderer. editz needs an ffmpeg with libass for text only; `libass_ffmpeg()` finds `[text] ffmpeg`, then ffmpeg-full, then PATH, and `editz doctor` checks it.
2. **Exact 33³ identity CLUT, not a Hald level** (no Hald level is 33; resampling 36/64 → 33 was no more accurate). Same red-fastest layout as a Hald CLUT.
3. **Library integrity**: `.json` is the commit point and records the `.cube` sha256; `flock` serialises publishes; slug names + plain-file checks keep paths inside `luts/`. A near-duplicate (mean LUT difference ≤ 1.0/255 and same grain/vignette) reuses the existing entry.
4. **Variable fonts become static instances** at sync time, renamed GDI-style, and the catalog stores the exact ASS `Fontname` + `Bold` that select each file; a libass test (opt-in) checks that the catalog font, not a fallback, is drawn.
5. **Contrast against the worst background** (90th/10th luminance percentile), WCAG ratio, auto box below 4.5.
6. **Base colour in grade-preview is labelled an approximation** of MediaSDK (`base_approximation: true` + note in every report).

**Relation to Plan 2b (planned, not merged):** this plan depends only on Plan 2a. It does not use 2b's `editz/ff.py`, `editz/views.py` or `tests/media.py`: `editz/raster.py` holds the few ffmpeg helpers stills need, `grade.flat_view_filter()` emits exactly the string 2b's `View.v360()` does (fov horizontal, `v_fov` from the aspect), and test stills live in `tests/images.py`. After both land, `grade.py` may import `View` instead; nothing else depends on it. Both plans add `numpy` to `pyproject.toml` (a trivial merge).

**Assumptions (flagged; change them here if wrong):**
1. libass selects fonts by legacy family (name ID 1) + bold flag, and loads every font in `fontsdir` (VSFilter-compatible behaviour). The opt-in libass test checks the result.
2. libass sizes a font so that usWinAscent + usWinDescent = the ASS font size (VSFilter compatibility). Layout and the safe-zone check depend on it; the libass test checks the drawn width to 10%.
3. Safe-zone defaults are estimates from third-party measurements (Task 1 lists them); no platform publishes organic-post margins.

**Out of scope (later plans):** caption placement scoring (`auto`), beat-timed events, burning text into video, reframe and export (2d); the Colorist/Director agents and their prompts (3).

---

## File Structure

```
editz/
  config.py      # MODIFY: [paths] luts_dir/fonts_dir, [looks], [text], [platforms.<name>.safe_zone] (+ defaults, merge)
  raster.py      # NEW: ffmpeg argv/runner for stills, numpy through a filter chain, atomic render-to-file
  looks.py       # NEW: Look model + validation, canonical colour chain, grain/vignette chain, base-colour approximation
  lut.py         # NEW: exact 33^3 identity CLUT, bake, Adobe .cube write/parse, table distance
  library.py     # NEW: luts/ entries: staged publish, verified load/list, near-duplicate reuse
  grade.py       # NEW: look application: grade-preview, thumbnails, grade (image / video / frame folder)
  platforms.py   # NEW: platform selection, safe-zone intersection, SafeRect
  contrast.py    # NEW: WCAG luminance/ratio, worst-case colour pick, auto box
  fonts.py       # NEW: fonts.json catalog, font validation, variable-font instancing, fonts add; curated set + sync
  ass.py         # NEW: ASS document: metrics/wrapping, safe-zone layout, styles, entry animations
  textpreview.py # NEW: libass ffmpeg resolver, text-preview build + render, safe-zone overlay
  doctor.py      # MODIFY: text_checks() (ffmpeg with libass, font library)
  cli.py         # MODIFY: bake-lut, looks [thumb], grade-preview, grade, fonts sync|add|list, text-preview; doctor
tests/
  images.py      # NEW: synthetic stills/clips/frame folders made with ffmpeg
  fontfix.py     # NEW: tiny valid TTFs (static or with a wght axis) built with fontTools
  test_config_2c.py test_raster.py test_looks.py test_lut.py test_library.py test_grade.py test_cli_looks.py
  test_platforms.py test_contrast.py test_fonts.py test_fonts_sync.py test_ass.py test_textpreview.py
  test_cli_text.py                                                        # NEW
pyproject.toml   # MODIFY: numpy, fonttools; pytest markers network, libass
config.toml      # MODIFY: commented [paths]/[looks]/[text]/[platforms.*] keys
README.md        # MODIFY: commands, ffmpeg-full requirement, roadmap
```

Boundaries: `looks.py` is the only place that knows filter syntax for looks; `lut.py` knows the `.cube` format and nothing about the library; `library.py` owns `luts/` and its integrity rules; `grade.py` is the only code that applies a look, so preview and grade can't drift. `ass.py` is pure (no ffmpeg, no files except reading font metrics) and is what Plan 2d's compose imports, together with `platforms.py`, `contrast.py` and `textpreview.libass_ffmpeg`. Only `fonts.sync_fonts` touches the network, through an injected `get`.

**Library layouts added by this plan:**

```
luts/                                # [paths] luts_dir (gitignored)
  <name>.cube                        # Adobe .cube, LUT_3D_SIZE 33
  <name>.json                        # {"version":1, "look":{name, tags, colour, finish, source, created_at, note},
                                     #  "lut_size":33, "cube":"<name>.cube", "cube_sha256", "filter"}
  <name>.thumb.png                   # 320x180 on [looks] reference_still or the synthetic card
  .lock
fonts/                               # [paths] fonts_dir (gitignored)
  fonts.json                         # {"version":1, "google_fonts_commit", "families":[{id, family, category, tags, roles,
                                     #   license, copyright, license_file, source, files:[{path, weight, italic,
                                     #   ass_name, ass_bold, sha256, origin, instance}]}]}
  google/<id>/<Family>-<Weight>.ttf  # synced (static files as is; variable fonts as static instances) + OFL.txt / LICENSE.txt
  user/<id>/<file>                   # `fonts add` copies (or files already under fonts/, recorded in place)
```

**Commands to know:** `uv run pytest -q` (no network, no libass needed), `EDITZ_NETWORK_TESTS=1 uv run pytest -m network` (real `fonts sync`, ~1 min), `uv run pytest -m libass -v` (needs an ffmpeg with libass, e.g. `brew install ffmpeg-full`).

## Tasks

---

### Task 1: Dependencies, config sections and test markers

**Files:**
- Modify: `pyproject.toml`, `uv.lock` (numpy, fonttools; pytest markers `network`, `libass`)
- Modify: `editz/config.py` (`[paths] luts_dir/fonts_dir`, `[looks]`, `[text]`, `[platforms.<name>.safe_zone]`)
- Test: `tests/test_config_2c.py`

- [ ] **Step 1: Decisions**

- numpy does the LUT tables and contrast maths; fontTools validates fonts, instantiates variable fonts and measures text. Both are pure wheels (no system libraries). Plan 2b also adds numpy: if 2b lands first, `uv add` just keeps its pin.
- `[paths] luts_dir` / `fonts_dir` follow 2a's `projects_dir`: unset means `<repo>/luts` and `<repo>/fonts` (both already gitignored); relative paths are relative to the repo root.
- `[platforms.<name>.safe_zone]` is the model Plan 2d reuses (export presets will add fields to `PlatformConfig`). A user table merges into the defaults key by key, so `[platforms.reels.safe_zone] top = 0.1` changes only that margin. A new platform must give all four margins.
- Safe-zone defaults (fractions of 1080×1920). None of the platforms publishes organic-post margins and third-party measurements disagree, so these are conservative middle values, chosen so the default intersection is exactly the spec's "top ~14%, bottom ~22%, right ~15%":

| platform | top | bottom | left | right | basis |
| --- | --- | --- | --- | --- | --- |
| reels | 0.12 (230 px) | 0.20 (384 px) | 0.05 | 0.12 (130 px) | guides give top 210–269 px, bottom 310–672 px (the larger figures are ad specs), right 65–84 px plus the action column |
| shorts | 0.12 (230 px) | 0.20 (384 px) | 0.05 | 0.15 (162 px) | organic checker 120/300/96 px; ad previews (Mar 2026) 241/381 px top/bottom and a 201 px right column |
| tiktok | 0.14 (269 px) | 0.22 (422 px) | 0.06 | 0.15 (162 px) | checkers give top 130–240 px, bottom 370–660 px, right action bar ~120 px |
| **intersection** | **0.14** | **0.22** | **0.06** | **0.15** | = spec |

Sources (2026): socialync.io/tools/safe-zones, adaptlypost.com/blog/social-media-safe-zones-2026-complete-guide, postplanify.com/tools/youtube-shorts-safe-zone-checker, adkit.so/tools/safe-zones/youtube, visu.network/tools/safe-zone-checker. They are tunable in `config.toml` when an app's UI changes.

- [ ] **Step 2: Add the dependencies and test markers**

Run: `uv add "numpy>=2.1" "fonttools>=4.60"`
Expected: `pyproject.toml` gains `"numpy>=2.1"` and `"fonttools>=4.60"`; uv.lock resolves numpy 2.5.x and fonttools 4.67.x (the versions this plan was checked with).

Then register the two new pytest markers. In `pyproject.toml`, replace:

```toml
    "needs_video: needs a real X5 .insv clip in EDITZ_SAMPLE_INSV",
]
```

with:

```toml
    "needs_video: needs a real X5 .insv clip in EDITZ_SAMPLE_INSV",
    "network: downloads from the internet (set EDITZ_NETWORK_TESTS=1)",
    "libass: renders text with an ffmpeg that has libass (skipped when there is none)",
]
```

- [ ] **Step 3: Write the failing tests**

Create `tests/test_config_2c.py`:

```python
from pathlib import Path

import pytest
from pydantic import ValidationError

import editz.config as config_mod
from editz.config import Config, fonts_root, load_config, luts_root


def test_library_dirs_default_under_repo():
    cfg = Config()
    assert luts_root(cfg) == config_mod.REPO_ROOT / "luts"
    assert fonts_root(cfg) == config_mod.REPO_ROOT / "fonts"


def test_library_dirs_from_config(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text(f'[paths]\nluts_dir = "{tmp_path / "L"}"\nfonts_dir = "my/fonts"\n')
    cfg = load_config(p)
    assert luts_root(cfg) == tmp_path / "L"
    assert fonts_root(cfg) == config_mod.REPO_ROOT / "my" / "fonts"


def test_platform_defaults():
    zones = {name: p.safe_zone for name, p in Config().platforms.items()}
    assert sorted(zones) == ["reels", "shorts", "tiktok"]
    assert zones["tiktok"].bottom == 0.22
    assert Config().looks.dedupe_threshold == 1.0
    assert Config().text.min_contrast == 4.5


def test_platform_override_merges_with_defaults(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[platforms.reels.safe_zone]\ntop = 0.1\n\n'
                 '[platforms.square.safe_zone]\ntop = 0.05\nbottom = 0.05\nleft = 0.05\nright = 0.05\n')
    cfg = load_config(p)
    assert cfg.platforms["reels"].safe_zone.top == 0.1
    assert cfg.platforms["reels"].safe_zone.bottom == 0.20  # default kept
    assert cfg.platforms["shorts"].safe_zone.right == 0.15  # untouched platform kept
    assert cfg.platforms["square"].safe_zone.left == 0.05


@pytest.mark.parametrize("body", [
    '[platforms.reels.safe_zone]\ntop = 0.6\n',
    '[platforms.new.safe_zone]\ntop = 0.1\n',  # a new platform must give all four margins
    '[platforms.Bad_Name.safe_zone]\ntop = 0.1\nbottom = 0.1\nleft = 0.1\nright = 0.1\n',
    '[looks]\ndedupe_threshold = -1\n',
    '[text]\nmin_contrast = 30\n',
    '[text]\nbogus = 1\n',
])
def test_invalid_2c_config_rejected(tmp_path: Path, body: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError):
        load_config(p)
```

- [ ] **Step 4: Run it to verify it fails**

Run: `uv run pytest tests/test_config_2c.py -q`
Expected: FAIL with `ImportError: cannot import name 'fonts_root' from 'editz.config'`

- [ ] **Step 5: Implement**

Replace `editz/config.py` with:

```python
import os
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, field_validator

REPO_ROOT = Path(__file__).resolve().parent.parent


class SdkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: Literal["container", "docker"] = "container"
    image: str = "editz-sdk:3.1.5"
    cpus: PositiveInt = 8
    memory: Annotated[str, StringConstraints(pattern=r"^\d+[kmgKMG]$")] = "16g"
    gl: Literal["xvfb", "egl"] = "xvfb"
    rosetta: bool = False


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projects_dir: Path | None = None  # default: <repo root>/projects; relative paths are relative to the repo root
    luts_dir: Path | None = None  # default: <repo root>/luts
    fonts_dir: Path | None = None  # default: <repo root>/fonts


class LooksConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Two baked LUTs closer than this (mean absolute difference over the 33^3 table, in 0-255 units) are the
    # same look: bake-lut reuses the existing entry. Measured: contrast +0.01 -> 0.25, saturation +0.05 -> 1.34.
    dedupe_threshold: float = Field(1.0, ge=0.0, le=10.0)
    reference_still: Path | None = None  # thumbnail background; default: a synthetic reference card


class TextConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # An ffmpeg built with libass (the `ass` filter). Default: Homebrew's keg-only ffmpeg-full if installed,
    # else `ffmpeg` on PATH. Homebrew's plain `ffmpeg` formula has no libass.
    ffmpeg: Path | None = None
    min_contrast: float = Field(4.5, ge=1.0, le=21.0)  # WCAG-style ratio below which text gets a box


Fraction = Annotated[float, Field(ge=0.0, le=0.45)]


class SafeZone(BaseModel):
    """Margins (fractions of the frame) covered by a platform's UI. Text stays inside the rest."""

    model_config = ConfigDict(extra="forbid")

    top: Fraction
    bottom: Fraction
    left: Fraction
    right: Fraction


class PlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    safe_zone: SafeZone


# Defaults for 1080x1920 organic posts (no platform publishes these; see the plan's sources). The intersection
# is top 14%, bottom 22%, left 6%, right 15%, as in the spec.
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}},
}
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()
    looks: LooksConfig = LooksConfig()
    text: TextConfig = TextConfig()
    platforms: dict[PlatformName, PlatformConfig] = Field(default_factory=dict, validate_default=True)

    @field_validator("platforms", mode="before")
    @classmethod
    def _merge_platform_defaults(cls, value):
        """[platforms.reels.safe_zone] top = 0.1 changes only that key; other platforms keep their defaults."""
        if not isinstance(value, dict):
            return value
        merged = {name: {"safe_zone": dict(p["safe_zone"])} for name, p in DEFAULT_PLATFORMS.items()}
        for name, p in value.items():
            if isinstance(p, PlatformConfig):
                p = p.model_dump()
            if not isinstance(p, dict):
                merged[name] = p
                continue
            base = merged.get(name, {})
            zone = {**base.get("safe_zone", {}), **(p.get("safe_zone") or {})}
            merged[name] = {**base, **p, "safe_zone": zone}
        return merged


def projects_root(cfg: Config) -> Path:
    """Where `editz new` creates projects. Read REPO_ROOT at call time so tests can patch it."""
    p = cfg.paths.projects_dir
    if p is None:
        return REPO_ROOT / "projects"
    p = p.expanduser()
    return p if p.is_absolute() else REPO_ROOT / p


def _repo_dir(p: Path | None, default: str) -> Path:
    if p is None:
        return REPO_ROOT / default
    p = p.expanduser()
    return p if p.is_absolute() else REPO_ROOT / p


def luts_root(cfg: Config) -> Path:
    """The look library: <name>.cube + <name>.json pairs."""
    return _repo_dir(cfg.paths.luts_dir, "luts")


def fonts_root(cfg: Config) -> Path:
    """The font library: synced and user fonts plus fonts.json."""
    return _repo_dir(cfg.paths.fonts_dir, "fonts")


def find_config_path() -> Path | None:
    """EDITZ_CONFIG (must exist), then ./config.toml, then <repo root>/config.toml."""
    env = os.environ.get("EDITZ_CONFIG")
    if env:
        p = Path(env).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"EDITZ_CONFIG points at a missing file: {p}")
        return p
    for candidate in (Path("config.toml"), REPO_ROOT / "config.toml"):
        if candidate.is_file():
            return candidate
    return None


def load_config(path: Path | None = None) -> Config:
    if path is None:
        path = find_config_path()
        if path is None:
            return Config()
    elif not path.exists():
        return Config()
    with path.open("rb") as f:
        return Config.model_validate(tomllib.load(f))
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_config_2c.py tests/test_config.py -q`
Expected: PASS (`28 passed`)

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock editz/config.py tests/test_config_2c.py
git commit -m "feat: config for the look/font libraries, text and platform safe zones"
```

---

### Task 2: ffmpeg stills helpers and synthetic test images

**Files:**
- Create: `editz/raster.py`
- Create: `tests/images.py`
- Test: `tests/test_raster.py`

- [ ] **Step 1: Decisions**

- `editz/raster.py` is this plan's only ffmpeg glue: argv builder, binary-stdout runner, numpy in/out of a filter chain, atomic render-to-file. It deliberately does not import Plan 2b's `editz/ff.py` (unmerged, still changing); the two overlap only in a 3-line argv helper, and either can adopt the other later.
- Runners take `(cmd, timeout, stdin)` and return `(code, stdout_bytes, stderr_text)`, never raising for a missing binary (127) or timeout (124), like 2a's `run_capture`.
- Paths inside filter arguments (`lut3d=file=…`, `ass=filename=…`) are refused if they contain `\ ' : , ; [ ] =` instead of being escaped: ffmpeg's two-level filter-graph escaping is easy to get wrong, and the paths editz builds (library folders, temp dirs) never need it.
- Every output goes to a temp sibling first and is renamed into place (2a's rule: no partial files).
- Synthetic stills: ffmpeg `testsrc2`, `smptehdbars`, `gradients`, `color`, `noise`. **`gradients` is not deterministic with only `seed=`** (five runs, five different MD5s on ffmpeg 9.0.1); with explicit colours, endpoints and `speed=0` it is. `color` sources are generated with `format=rgb24` so a white field reads back as exactly 255 (through the default YUV path it reads 253).

- [ ] **Step 2: Create the test image helpers**

Create `tests/images.py`:

```python
"""Synthetic stills made with ffmpeg, so look/text tests need no real footage.

testsrc2 has saturated colours and gradients; `gradients` gives smooth ramps; `color` gives flat fields
whose luminance is known exactly (for the contrast picker); `noise` exercises every LUT cell.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

SOURCES = {
    "testsrc2": "testsrc2=s={w}x{h}",
    "bars": "smptehdbars=s={w}x{h}",
    # explicit colours, endpoints and speed=0: with only a seed, `gradients` differs run to run
    "gradient": "gradients=s={w}x{h}:c0=0x1b2a49:c1=0xf2c38b:c2=0xd1495b:c3=0x00798c:n=4:x0=0:y0=0:x1={w}:y1={h}:speed=0",
    "noise": "color=c=gray:s={w}x{h},noise=alls=100:allf=u",
}


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def still(path: Path, kind: str = "testsrc2", width: int = 320, height: int = 180) -> Path:
    _ffmpeg("-f", "lavfi", "-i", SOURCES[kind].format(w=width, h=height), "-frames:v", "1", str(path))
    return path


def flat(path: Path, colour: str, width: int = 108, height: int = 192) -> Path:
    """A flat colour field, e.g. flat(p, 'white') or flat(p, '0x202020'), generated in RGB so values are exact."""
    _ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s={width}x{height},format=rgb24", "-frames:v", "1", str(path))
    return path


def split(path: Path, top: str, bottom: str, width: int = 108, height: int = 192) -> Path:
    """Top half one colour, bottom half another (text placed top vs bottom sees different backgrounds)."""
    _ffmpeg("-f", "lavfi", "-i", f"color=c={top}:s={width}x{height // 2},format=rgb24",
            "-f", "lavfi", "-i", f"color=c={bottom}:s={width}x{height - height // 2},format=rgb24",
            "-filter_complex", "[0][1]vstack", "-frames:v", "1", str(path))
    return path


def clip(path: Path, seconds: int = 1, fps: int = 10, width: int = 160, height: int = 90) -> Path:
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={width}x{height}:r={fps}:d={seconds}",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path))
    return path


def frames(folder: Path, count: int = 5, width: int = 128, height: int = 64) -> Path:
    """An equirect-shaped JPG sequence named like stitch output (frame_1.jpg ... frame_<count>.jpg)."""
    folder.mkdir(parents=True, exist_ok=True)
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={width}x{height}:r=10", "-frames:v", str(count),
            "-start_number", "1", str(folder / "frame_%d.jpg"))
    return folder
```

- [ ] **Step 3: Write the failing tests**

Create `tests/test_raster.py`:

```python
from pathlib import Path

import numpy as np
import pytest
from images import flat, needs_ffmpeg, still

from editz.raster import (
    RasterError, chain, ffmpeg_argv, filter_path, filter_rgb, image_size, read_rgb, render_to, rgb_of, run_ff,
)


def test_argv_and_chain():
    assert ffmpeg_argv("-i", "a.png", binary="/x/ffmpeg") == [
        "/x/ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", "a.png"]
    assert chain("", "eq=contrast=1.1", "") == "eq=contrast=1.1"
    assert chain("", "") == "null"


def test_run_ff_reports_stderr():
    assert run_ff(["ffmpeg"], run=lambda cmd, t, i: (0, b"ok", "")) == b"ok"
    with pytest.raises(RasterError, match="exit 1.*Invalid"):
        run_ff(["ffmpeg"], run=lambda cmd, t, i: (1, b"", "Invalid data"))


def test_filter_path_refuses_escaping(tmp_path: Path):
    assert filter_path(Path("/a/b c/x.cube")) == "/a/b c/x.cube"
    for bad in ("/a:b/x.cube", "/a/it's.cube", "/a/b,c.cube", "/a/[x].cube"):
        with pytest.raises(RasterError, match="must not contain"):
            filter_path(Path(bad))


def test_rgb_of_checks_size():
    assert rgb_of(bytes([255, 0, 0]), 1, 1).tolist() == [[[1.0, 0.0, 0.0]]]
    with pytest.raises(RasterError, match="expected 6"):
        rgb_of(bytes(3), 2, 1)


@needs_ffmpeg
def test_filter_rgb_identity_and_negate():
    px = np.linspace(0, 1, 4 * 2 * 3).reshape(2, 4, 3)
    assert filter_rgb(px, "") == pytest.approx(px, abs=1 / 65535)
    assert filter_rgb(px, "negate") == pytest.approx(1 - px, abs=2 / 65535)


@needs_ffmpeg
def test_read_rgb_and_size(tmp_path: Path):
    img = flat(tmp_path / "w.png", "white", 40, 20)
    assert image_size(img) == (40, 20)
    assert read_rgb(img, 8, 4).mean() == pytest.approx(1.0)
    assert image_size(still(tmp_path / "t.png")) == (320, 180)
    with pytest.raises(RasterError, match="cannot read the size"):
        image_size(tmp_path / "missing.png")


@needs_ffmpeg
def test_render_to_is_atomic(tmp_path: Path):
    src = flat(tmp_path / "w.png", "white", 16, 16)
    out = tmp_path / "out" / "x.png"
    render_to(out, lambda tmp: ffmpeg_argv("-i", str(src), "-vf", "negate", str(tmp)))
    assert read_rgb(out, 4, 4).mean() == pytest.approx(0.0)
    with pytest.raises(RasterError):
        render_to(tmp_path / "y.png", lambda tmp: ffmpeg_argv("-i", str(tmp_path / "missing.png"), str(tmp)))
    assert not (tmp_path / "y.png").exists()
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["x.png"]  # no temp files left behind
```

- [ ] **Step 4: Run it to verify it fails**

Run: `uv run pytest tests/test_raster.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.raster'`

- [ ] **Step 5: Implement `editz/raster.py`**

Create `editz/raster.py`:

```python
"""ffmpeg-backed stills: run filter chains on images, read pixels into numpy, write PNGs atomically.

Host side only. Every call takes an injectable runner so tests can fake ffmpeg. (Plan 2b adds `editz/ff.py`
with general ffmpeg helpers; this module only covers the stills Plan 2c needs and does not depend on it.)
"""
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np

FFMPEG_TIMEOUT = 600
BytesRunner = Callable[[list[str], int, bytes | None], tuple[int, bytes, str]]


class RasterError(Exception):
    pass


def ffmpeg_argv(*args: str, binary: str = "ffmpeg") -> list[str]:
    """A quiet, non-interactive ffmpeg argv that overwrites outputs."""
    return [binary, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args]


def run_bytes(cmd: list[str], timeout: int = FFMPEG_TIMEOUT, stdin: bytes | None = None) -> tuple[int, bytes, str]:
    """Run to completion with binary stdin/stdout. Never raises for a missing binary (127) or a timeout (124)."""
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return 127, b"", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    except subprocess.TimeoutExpired:
        return 124, b"", f"timed out after {timeout}s: {' '.join(cmd)}"
    return p.returncode, p.stdout, p.stderr.decode(errors="replace")


def run_ff(cmd: list[str], run: BytesRunner = run_bytes, stdin: bytes | None = None,
           timeout: int = FFMPEG_TIMEOUT) -> bytes:
    code, out, err = run(cmd, timeout, stdin)
    if code != 0:
        raise RasterError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return out


_UNSAFE = re.compile(r"[\\':,;\[\]=]")


def filter_path(path: Path) -> str:
    """A path for use inside a filter argument (lut3d=file=..., ass=...). ffmpeg's filter-graph escaping
    is fiddly, so editz refuses paths that would need it instead of escaping them."""
    s = str(path)
    if _UNSAFE.search(s):
        raise RasterError(f"{s}: paths used inside ffmpeg filters must not contain \\ ' : , ; [ ] or =")
    return s


def chain(*parts: str) -> str:
    """Join filter-chain fragments, skipping empty ones; 'null' when nothing is left."""
    kept = [p for p in parts if p]
    return ",".join(kept) if kept else "null"


def rgb_of(raw: bytes, width: int, height: int, bits: int = 8) -> np.ndarray:
    """Raw rgb24 / rgb48le bytes -> float array (height, width, 3) in 0..1."""
    dtype, scale = (np.uint8, 255.0) if bits == 8 else (np.dtype("<u2"), 65535.0)
    n = width * height * 3
    arr = np.frombuffer(raw, dtype=dtype)
    if arr.size != n:
        raise RasterError(f"expected {n} samples from ffmpeg, got {arr.size}")
    return arr.reshape(height, width, 3).astype(np.float64) / scale


def filter_rgb(pixels: np.ndarray, filters: str, run: BytesRunner = run_bytes, bits: int = 16) -> np.ndarray:
    """Push an (h, w, 3) 0..1 array through an ffmpeg filter chain; return the result as 0..1 floats."""
    h, w, _ = pixels.shape
    fmt = "rgb48le" if bits == 16 else "rgb24"
    dtype, scale = (np.dtype("<u2"), 65535) if bits == 16 else (np.uint8, 255)
    data = np.round(np.clip(pixels, 0, 1) * scale).astype(dtype).tobytes()
    cmd = ffmpeg_argv("-f", "rawvideo", "-pix_fmt", fmt, "-s", f"{w}x{h}", "-i", "-",
                      "-vf", chain(filters, f"format={fmt}"), "-f", "rawvideo", "-pix_fmt", fmt, "-")
    return rgb_of(run_ff(cmd, run, stdin=data), w, h, bits)


def read_rgb(path: Path, width: int, height: int, run: BytesRunner = run_bytes, pre: str = "") -> np.ndarray:
    """Decode the first frame of an image/video, optionally filtered, scaled to width x height, as 0..1 RGB."""
    cmd = ffmpeg_argv("-i", str(path), "-frames:v", "1",
                      "-vf", chain(pre, f"scale={width}:{height}:flags=area", "format=rgb24"),
                      "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    return rgb_of(run_ff(cmd, run), width, height)


def image_size(path: Path, run: BytesRunner = run_bytes) -> tuple[int, int]:
    """(width, height) of an image or the first video stream, via ffprobe."""
    code, out, err = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0:s=x", str(path)], 60, None)
    m = re.match(rb"\s*(\d+)x(\d+)", out or b"")
    if code != 0 or not m:
        raise RasterError(f"cannot read the size of {path}: {err.strip() or 'no video stream'}")
    return int(m[1]), int(m[2])


def temp_sibling(path: Path) -> Path:
    """A temp file name next to `path` (same folder, so os.replace is atomic), keeping the extension."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=path.suffix)
    os.close(fd)
    return Path(tmp)


def render_to(out: Path, make_cmd: Callable[[Path], list[str]], run: BytesRunner = run_bytes,
              timeout: int = FFMPEG_TIMEOUT) -> Path:
    """Run an ffmpeg argv that writes to a temp sibling of `out`, then move it into place: no partial outputs."""
    tmp = temp_sibling(out)
    try:
        run_ff(make_cmd(tmp), run, timeout=timeout)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise RasterError(f"ffmpeg wrote nothing for {out}")
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_raster.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 7: Commit**

```bash
git add editz/raster.py tests/images.py tests/test_raster.py
git commit -m "feat: ffmpeg stills helpers and synthetic test images"
```

---

### Task 3: Look model, filter chains and the base-colour approximation

**Files:**
- Create: `editz/looks.py`
- Test: `tests/test_looks.py`

- [ ] **Step 1: Decisions**

- A `Look` is `colour` (bakeable: `eq`, `hue`, `colorbalance`, `curves`) + `finish` (not bakeable: `grain`, `vignette`) + metadata (`name`, `tags`, `source.project/reel`, `created_at`, `note`). `extra="forbid"` everywhere, so a typo in an agent's JSON fails loudly.
- **Canonical chain** `format=yuv444p, eq, hue, format=gbrp16le, colorbalance, curves`, with default-valued parts (and their format conversions) left out, so the identity look is the empty chain. Checked on ffmpeg 9.0.1 with `-v debug`: `eq` only accepts 8-bit YUV (it negotiates `yuv444p` even from 16-bit input), `hue` takes up to 10-bit YUV, `colorbalance`/`curves` take 16-bit RGB. 4:4:4 matters: with 4:2:0 the chroma of neighbouring LUT cells would mix.
- **Validation ranges** (tighter than ffmpeg's where ffmpeg's are useless for a look): eq brightness ±0.3, contrast 0.5–2, saturation 0–2.5, gamma 0.5–2; hue shift ±180°, saturation 0–2.5; colorbalance shifts ±0.5; curves = one ffmpeg preset or 2–16 points per channel with strictly increasing x; grain 0–40 (ffmpeg `noise` strength on luma); vignette 0–π/2 (ffmpeg `vignette` lens angle; it has no separate strength: a wider angle is a stronger vignette).
- Names are lowercase slugs (`^[a-z0-9][a-z0-9-]{0,63}$`, so no `/`, `..` or dots): they become library file names. `slugify("Warm Film #2") == "warm-film-2"` is offered in the error.
- **ffmpeg `colorbalance` ranges are not what the names suggest.** Measured with +0.3 on a grey ramp: `shadows` acts fully below lightness 0.1 and fades by 0.25; `midtones` peaks at 0.25 and fades by 0.4; `highlights` acts from 0.3 up. Recorded in the model docstring so the Colorist prompt (Plan 3) can say so.
- **Base colour approximation.** MediaSDK's 11 base params are applied inside the SDK at stitch time with unpublished maths. `base_colour_filter` maps each to one ffmpeg control (table in its docstring) only so the Colorist can judge direction and rough strength on proxy stills; every report that used it says `base_approximation: true` plus a note. Warmth/tint use `colorchannelmixer` (a plain channel gain) rather than `colorbalance`, because of the odd ranges above.
- Grain uses `noise=c0s=<g>:c0f=t+u:all_seed=<seed>` on yuv444p (luma only). Measured: the same `all_seed` gives identical frames across runs and thread counts; `c0_seed` alone has no effect on ffmpeg 9.0.1, so `all_seed` it is. `look_seed(name, salt)` derives a stable 31-bit seed.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_looks.py`:

```python
import numpy as np
import pytest
from images import needs_ffmpeg
from pydantic import ValidationError

from editz.looks import (
    ColorBalance, Colour, Curves, Eq, Finish, Hue, Look, Rgb, base_colour_filter, colour_filter, finish_filter,
    look_seed, slugify,
)
from editz.raster import filter_rgb
from editz.stitch import ColorParams


def test_names_and_slugs():
    assert slugify("  Warm Film #2 ") == "warm-film-2"
    assert Look(name="warm-film-2").name == "warm-film-2"
    for bad in ("Warm", "-x", "a/b", "../x", "a" * 65, ""):
        with pytest.raises(ValidationError):
            Look(name=bad)
    with pytest.raises(ValidationError, match="invalid tag"):
        Look(name="x", tags=["Golden Hour"])


@pytest.mark.parametrize("bad", [
    {"eq": {"contrast": 3}}, {"eq": {"brightness": -0.5}}, {"hue": {"shift": 200}},
    {"colorbalance": {"shadows": {"r": 0.8}}}, {"curves": {"preset": "none"}},
    {"curves": {"master": [[0, 0], [0, 1]]}}, {"curves": {"master": [[0, 0]]}},
    {"curves": {"preset": "vintage", "red": [[0, 0], [1, 1]]}}, {"bogus": 1},
])
def test_colour_validation(bad):
    with pytest.raises(ValidationError):
        Colour.model_validate(bad)


def test_finish_validation():
    with pytest.raises(ValidationError):
        Finish(grain=41)
    with pytest.raises(ValidationError):
        Finish(vignette=2.0)


def test_identity_look_has_no_filters():
    assert colour_filter(Colour()) == ""
    assert finish_filter(Finish(), seed=1) == ""
    assert base_colour_filter(ColorParams()) == ""


def test_colour_filter_canonical_order():
    colour = Colour(
        eq=Eq(contrast=1.15, saturation=1.25),
        hue=Hue(shift=8),
        colorbalance=ColorBalance(shadows=Rgb(r=0.08), highlights=Rgb(b=-0.05), preserve_lightness=True),
        curves=Curves(preset="vintage"),
    )
    assert colour_filter(colour) == (
        "format=yuv444p,eq=brightness=0:contrast=1.15:saturation=1.25:gamma=1,hue=h=8:s=1,"
        "format=gbrp16le,colorbalance=rs=0.08:bh=-0.05:pl=1,curves=preset=vintage")
    rgb_only = Colour(curves=Curves(master=[(0, 0.05), (0.5, 0.55), (1, 1)]))
    assert colour_filter(rgb_only) == "format=gbrp16le,curves=master='0/0.05 0.5/0.55 1/1'"


def test_finish_filter_and_seed():
    assert finish_filter(Finish(grain=12, vignette=0.5), seed=7) == (
        "format=yuv444p,noise=c0s=12:c0f=t+u:all_seed=7,vignette=angle=0.5")
    assert look_seed("warm") == look_seed("warm") != look_seed("warm", "reel-2")
    assert 0 <= look_seed("x") < 2**31


def test_base_colour_filter_mapping():
    f = base_colour_filter(ColorParams(exposure=50, contrast=20, warmth=70, shadows=30, definition=25))
    assert f == ("format=gbrpf32le,exposure=exposure=1,format=yuv444p,"
                 "eq=brightness=0:contrast=1.1:saturation=1:gamma=1,"
                 "format=gbrp16le,curves=master='0/0 0.25/0.28 1/1',colorchannelmixer=rr=1.14:gg=1:bb=0.86,"
                 "format=yuv444p,unsharp=13:13:0.2:5:5:0")


@needs_ffmpeg
def test_base_colour_filter_directions():
    """Each approximated param moves the image the way its name says."""
    px = np.full((8, 8, 3), 0.5)
    mean = lambda c: filter_rgb(px, base_colour_filter(c)).mean(axis=(0, 1))  # noqa: E731
    assert mean(ColorParams(exposure=40)).mean() > 0.6
    assert mean(ColorParams(brightness=-60)).mean() < 0.45
    r, g, b = mean(ColorParams(warmth=80))
    assert r > 0.52 and b < 0.48
    assert mean(ColorParams(tint=80))[1] < 0.48


@needs_ffmpeg
def test_every_look_part_runs_in_ffmpeg():
    px = np.random.default_rng(1).random((6, 10, 3))
    colour = Colour(eq=Eq(brightness=0.05, gamma=0.9), hue=Hue(shift=-20, saturation=1.3),
                    colorbalance=ColorBalance(midtones=Rgb(g=0.1)),
                    curves=Curves(red=[(0, 0), (0.5, 0.6), (1, 1)], blue=[(0, 0.1), (1, 0.9)]))
    out = filter_rgb(px, colour_filter(colour))
    assert out.shape == px.shape and np.abs(out - px).mean() > 0.02
    for preset in ("vintage", "strong_contrast", "cross_process"):
        filter_rgb(px, colour_filter(Colour(curves=Curves(preset=preset))))
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_looks.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.looks'`

- [ ] **Step 4: Implement `editz/looks.py`**

Create `editz/looks.py`:

```python
"""Looks: an ffmpeg colour chain (baked into a .cube) plus grain and vignette (applied live).

The colour part always runs in one canonical order and pixel format, so a look means the same thing whether it
is baked (bake-lut), previewed (grade-preview) or applied (grade):

    format=yuv444p, eq, hue, format=gbrp16le, colorbalance, curves

`eq` only works on 8-bit YUV and `hue` on YUV, so they run first in yuv444p (never 4:2:0: chroma subsampling
would mix neighbouring LUT cells); `colorbalance` and `curves` run in 16-bit RGB. Parts left at their
defaults are left out, and so are the format conversions they would need.
"""
import hashlib
import math
import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from editz.stitch import ColorParams

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class LookError(Exception):
    pass


def slugify(text: str) -> str:
    """'Warm Film #2' -> 'warm-film-2'. The result still has to pass validate_look_name."""
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")[:64].rstrip("-")


def validate_look_name(name: str) -> str:
    """Look names become file names in the library (luts/<name>.cube), so they are lowercase slugs."""
    if not _NAME_RE.match(name):
        raise ValueError(f"invalid look name {name!r}: lowercase letters, digits and '-', starting with a "
                         f"letter/digit, at most 64 (try {slugify(name)!r})")
    return name


def _tag(tag: str) -> str:
    if not _TAG_RE.match(tag):
        raise ValueError(f"invalid tag {tag!r}: lowercase letters, digits and '-' (max 32)")
    return tag


LookName = Annotated[str, AfterValidator(validate_look_name)]
Tag = Annotated[str, AfterValidator(_tag)]


class Eq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brightness: float = Field(0.0, ge=-0.3, le=0.3)
    contrast: float = Field(1.0, ge=0.5, le=2.0)
    saturation: float = Field(1.0, ge=0.0, le=2.5)
    gamma: float = Field(1.0, ge=0.5, le=2.0)


Shift = Annotated[float, Field(ge=-0.5, le=0.5)]


class Rgb(BaseModel):
    model_config = ConfigDict(extra="forbid")

    r: Shift = 0.0
    g: Shift = 0.0
    b: Shift = 0.0


class ColorBalance(BaseModel):
    """ffmpeg colorbalance: per-range r/g/b shifts (ffmpeg allows +-1; looks stay within +-0.5).

    Measured on ffmpeg 9.0.1 (a +0.3 shift on a grey ramp): `shadows` acts fully below lightness 0.1 and fades
    out by 0.25, `midtones` peaks at 0.25 and fades out by 0.4, `highlights` acts from 0.3 up. So "midtones"
    are darker than the name suggests; the Colorist should judge on previews, not the names.
    """

    model_config = ConfigDict(extra="forbid")

    shadows: Rgb = Rgb()
    midtones: Rgb = Rgb()
    highlights: Rgb = Rgb()
    preserve_lightness: bool = False


CurvePreset = Literal[
    "color_negative", "cross_process", "darker", "increase_contrast", "lighter",
    "linear_contrast", "medium_contrast", "negative", "strong_contrast", "vintage",
]
Unit = Annotated[float, Field(ge=0.0, le=1.0)]
Points = Annotated[list[tuple[Unit, Unit]], Field(min_length=2, max_length=16)]


def _increasing(points: list[tuple[float, float]] | None) -> list[tuple[float, float]] | None:
    if points is not None and any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError("curve points need strictly increasing x")
    return points


CurvePoints = Annotated[Points | None, AfterValidator(_increasing)]


class Curves(BaseModel):
    """Either an ffmpeg preset or explicit [x, y] points per channel (0..1), not both."""

    model_config = ConfigDict(extra="forbid")

    preset: CurvePreset | None = None
    master: CurvePoints = None
    red: CurvePoints = None
    green: CurvePoints = None
    blue: CurvePoints = None

    @model_validator(mode="after")
    def _one_kind(self) -> "Curves":
        if self.preset and any(getattr(self, c) for c in ("master", "red", "green", "blue")):
            raise ValueError("give a curves preset or points, not both")
        return self


class Hue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shift: float = Field(0.0, ge=-180.0, le=180.0)  # degrees
    saturation: float = Field(1.0, ge=0.0, le=2.5)


class Colour(BaseModel):
    """Everything that can be baked into a 3D LUT."""

    model_config = ConfigDict(extra="forbid")

    eq: Eq = Eq()
    hue: Hue = Hue()
    colorbalance: ColorBalance = ColorBalance()
    curves: Curves = Curves()


class Finish(BaseModel):
    """What a LUT can't hold: it depends on position (vignette) or changes per frame (grain)."""

    model_config = ConfigDict(extra="forbid")

    grain: int = Field(0, ge=0, le=40)  # ffmpeg noise strength on luma (0 = off)
    vignette: float = Field(0.0, ge=0.0, le=math.pi / 2)  # ffmpeg vignette lens angle in radians (0 = off)


class LookSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str | None = None
    reel: int | None = None


class Look(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: LookName
    tags: Annotated[list[Tag], Field(max_length=12)] = []
    colour: Colour = Colour()
    finish: Finish = Finish()
    source: LookSource = LookSource()
    created_at: datetime | None = None
    note: Annotated[str, Field(max_length=200)] = ""


def _num(x: float) -> str:
    return f"{x:.6g}"


def _points(points: list[tuple[float, float]]) -> str:
    return " ".join(f"{_num(x)}/{_num(y)}" for x, y in points)


def eq_filter(eq: Eq) -> str:
    if eq == Eq():
        return ""
    return (f"eq=brightness={_num(eq.brightness)}:contrast={_num(eq.contrast)}:"
            f"saturation={_num(eq.saturation)}:gamma={_num(eq.gamma)}")


def hue_filter(hue: Hue) -> str:
    return "" if hue == Hue() else f"hue=h={_num(hue.shift)}:s={_num(hue.saturation)}"


def colorbalance_filter(cb: ColorBalance) -> str:
    if cb.model_copy(update={"preserve_lightness": False}) == ColorBalance():
        return ""
    parts = []
    for prefix, rgb in (("s", cb.shadows), ("m", cb.midtones), ("h", cb.highlights)):
        for ch in "rgb":
            v = getattr(rgb, ch)
            if v:
                parts.append(f"{ch}{prefix}={_num(v)}")
    if cb.preserve_lightness:
        parts.append("pl=1")
    return "colorbalance=" + ":".join(parts)


def curves_filter(curves: Curves) -> str:
    if curves.preset:
        return f"curves=preset={curves.preset}"
    parts = [f"{key}='{_points(pts)}'" for key, pts in
             (("master", curves.master), ("red", curves.red), ("green", curves.green), ("blue", curves.blue)) if pts]
    return "curves=" + ":".join(parts) if parts else ""


def colour_filter(colour: Colour) -> str:
    """The colour part of a look as an ffmpeg filter chain ('' for the identity look)."""
    yuv = [f for f in (eq_filter(colour.eq), hue_filter(colour.hue)) if f]
    rgb = [f for f in (colorbalance_filter(colour.colorbalance), curves_filter(colour.curves)) if f]
    parts = (["format=yuv444p", *yuv] if yuv else []) + (["format=gbrp16le", *rgb] if rgb else [])
    return ",".join(parts)


def finish_filter(finish: Finish, seed: int) -> str:
    """Grain then vignette, on 4:4:4 YUV so the grain is on luma only. Same seed -> same grain, every run."""
    parts = []
    if finish.grain:
        parts.append(f"noise=c0s={finish.grain}:c0f=t+u:all_seed={seed}")
    if finish.vignette:
        parts.append(f"vignette=angle={_num(finish.vignette)}")
    return ",".join(["format=yuv444p", *parts]) if parts else ""


def base_colour_filter(c: ColorParams) -> str:
    """An ffmpeg APPROXIMATION of MediaSDK's base colour params (Colorist pass 1).

    MediaSDK applies these inside the SDK at stitch time with its own (unpublished) maths, so this is only a
    stand-in for judging direction and rough strength on proxy stills; the real result exists only after
    `editz stitch-frames`. Each -100..100 param maps to one ffmpeg control:

      exposure   -> exposure EV = value/50 (+-2 stops)       contrast   -> eq contrast 1 + value/200
      brightness -> eq brightness value/500 (+-0.2)          saturation -> eq saturation 1 + value/100
      shadows    -> curves point (0.25, 0.25 + value/1000)   highlights -> curves point (0.75, 0.75 + value/1000)
      blackpoint -> curves start: >0 crushes to (value/700, 0), <0 lifts to (0, -value/700)
      vibrance   -> vibrance intensity value/100             definition -> unsharp 13x13 luma amount value/125
      warmth     -> colorchannelmixer red x(1 + value/500), blue x(1 - value/500)
      tint       -> colorchannelmixer green x(1 - value/500) (positive tint = magenta, as in photo editors)
    """
    parts: list[str] = []
    if c.exposure:
        parts.append(f"format=gbrpf32le,exposure=exposure={_num(c.exposure / 50)}")
    eq = Eq(contrast=1 + c.contrast / 200, brightness=c.brightness / 500, saturation=1 + c.saturation / 100)
    if (f := eq_filter(eq)):
        parts += ["format=yuv444p", f]
    pts = [(c.blackpoint / 700, 0.0) if c.blackpoint > 0 else (0.0, -c.blackpoint / 700)]
    if c.shadows:
        pts.append((0.25, 0.25 + c.shadows / 1000))
    if c.highlights:
        pts.append((0.75, 0.75 + c.highlights / 1000))
    pts.append((1.0, 1.0))
    rgb: list[str] = []
    if c.blackpoint or c.shadows or c.highlights:
        rgb.append(f"curves=master='{_points(pts)}'")
    if c.warmth or c.tint:
        rgb.append(f"colorchannelmixer=rr={_num(1 + c.warmth / 500)}:gg={_num(1 - c.tint / 500)}:"
                   f"bb={_num(1 - c.warmth / 500)}")
    if c.vibrance:
        rgb.append(f"vibrance=intensity={_num(c.vibrance / 100)}")
    if rgb:
        parts += ["format=gbrp16le", *rgb]
    if c.definition:
        parts += ["format=yuv444p", f"unsharp=13:13:{_num(c.definition / 125)}:5:5:0"]
    return ",".join(parts)


def look_seed(name: str, salt: str = "") -> int:
    """A stable grain seed for a look (and e.g. a reel), so re-renders are bit-identical."""
    return int.from_bytes(hashlib.sha256(f"{name}\0{salt}".encode()).digest()[:4], "big") & 0x7FFFFFFF
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_looks.py -q`
Expected: PASS (`17 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/looks.py tests/test_looks.py
git commit -m "feat: look model, canonical ffmpeg colour chain, base-colour approximation"
```

---

### Task 4: Baking a 33³ LUT and the .cube format

**Files:**
- Create: `editz/lut.py`
- Test: `tests/test_lut.py`

- [ ] **Step 1: Decisions (all measured on ffmpeg 9.0.1)**

- **No HALD level gives 33.** `haldclutsrc=level=L` makes an L²-point cube (level 5 → 25, 6 → 36, 8 → 64) in an L³×L³ image; it emits rgb24, red fastest, then green, then blue (checked: its pixels equal `round(i·255/(N−1))` in that order). So the identity CLUT is built directly: an exact 33-point grid in the same Hald order, as a 1089×33 rgb48 image (row = blue, column = red + 33·green), pushed through the chain as rawvideo, read back as rgb48. I also tried haldclutsrc level 6 and 8 + trilinear resampling to 33: round-trip errors were the same or slightly worse (mean 0.26–1.24/255) and it adds a resampling step, so the exact grid wins.
- **.cube**: Adobe Cube LUT Specification 1.0 — `TITLE "<name>"`, `LUT_3D_SIZE 33`, `DOMAIN_MIN 0.0 0.0 0.0`, `DOMAIN_MAX 1.0 1.0 1.0`, then 35 937 lines `R G B` (6 decimals) with **red changing fastest**. `table[b, g, r]` in C order is exactly that order.
- **Ordering verified by round trip**: applying the baked `.cube` with `lut3d` (tetrahedral, the default) vs applying the chain directly, on four test images: mean |Δ| 0.42 (testsrc2), 0.49 (bars), 0.84 (gradient), 0.86 (noise) /255; max 3–5. The same table written blue-fastest gives mean 31–77/255 (the control test), and the identity cube is exact (bake error < 1e-4; lut3d identity mean ≤ 0.46, max 1).
- **Near-duplicate metric**: mean |Δ| over the two tables in 0–255 units. Measured against a sample look: contrast +0.01 → 0.25, saturation +0.05 → 1.34, hue +3° → 2.10, no curves → 18.3. Default threshold 1.0 (`[looks] dedupe_threshold`).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_lut.py`:

```python
"""The baked .cube must reproduce the filter chain: this is what proves the cube ordering is right."""
from pathlib import Path

import numpy as np
import pytest
from images import needs_ffmpeg, still

from editz.looks import ColorBalance, Colour, Curves, Eq, Hue, Rgb, colour_filter
from editz.lut import (
    CubeError, bake_table, cube_text, identity_grid, parse_cube, read_cube, table_distance,
)
from editz.raster import ffmpeg_argv, rgb_of, run_ff

LOOK = Colour(
    eq=Eq(brightness=0.04, contrast=1.15, saturation=1.25, gamma=0.95),
    hue=Hue(shift=8, saturation=1.05),
    colorbalance=ColorBalance(shadows=Rgb(r=0.08, b=-0.06), midtones=Rgb(r=0.03), highlights=Rgb(b=-0.05)),
    curves=Curves(preset="vintage"),
)


def test_identity_grid_layout():
    g = identity_grid(3)
    assert g.shape == (3, 9, 3)
    assert g[0, 1].tolist() == [0.5, 0, 0]  # red changes fastest along a row
    assert g[0, 3].tolist() == [0, 0.5, 0]  # then green
    assert g[1, 0].tolist() == [0, 0, 0.5]  # blue is the row


def test_cube_text_roundtrip():
    table = identity_grid(2).reshape(2, 2, 2, 3)
    text = cube_text(table, 'warm "film"')
    assert text.splitlines()[:6] == [
        "TITLE \"warm 'film'\"", "LUT_3D_SIZE 2", "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0",
        "0.000000 0.000000 0.000000", "1.000000 0.000000 0.000000"]  # red fastest
    assert np.array_equal(parse_cube(text), table)


@pytest.mark.parametrize(("text", "match"), [
    ("LUT_3D_SIZE 2\n0 0 0\n", "expected 8 entries"),
    ("0 0 0\n", "LUT_3D_SIZE"),
    ("LUT_1D_SIZE 4\n", "1D"),
    ("LUT_3D_SIZE 2\nDOMAIN_MAX 2 2 2\n", "domain"),
    ("LUT_3D_SIZE 2\n0 0 x\n", "line 2"),
])
def test_parse_cube_errors(text, match):
    with pytest.raises(CubeError, match=match):
        parse_cube(text)


def test_table_distance():
    a = np.zeros((2, 2, 2, 3))
    assert table_distance(a, a + 1 / 255) == pytest.approx(1.0)
    assert table_distance(a, np.zeros((3, 3, 3, 3))) == float("inf")


@needs_ffmpeg
def test_identity_bake_is_exact():
    assert np.abs(bake_table("") - identity_grid().reshape(33, 33, 33, 3)).max() < 1e-4


def _rgb24(path: Path, vf: str) -> np.ndarray:
    raw = run_ff(ffmpeg_argv("-i", str(path), "-vf", f"{vf},format=rgb24", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"))
    return rgb_of(raw, 320, 180) * 255


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["testsrc2", "bars", "gradient", "noise"])
def test_baked_cube_matches_filter_chain(tmp_path: Path, kind: str):
    img = still(tmp_path / f"{kind}.png", kind)
    cube = tmp_path / "look.cube"
    cube.write_text(cube_text(bake_table(colour_filter(LOOK)), "look"))
    direct = _rgb24(img, colour_filter(LOOK))
    via_lut = _rgb24(img, f"lut3d=file={cube}")
    diff = np.abs(direct - via_lut)
    assert diff.mean() <= 1.5  # measured 0.42-0.86 on ffmpeg 9.0.1
    assert diff.max() <= 8  # measured 3-5


@needs_ffmpeg
def test_wrong_ordering_would_be_caught(tmp_path: Path):
    """Control: the same table written blue-fastest is far off, so the test above really checks the ordering."""
    img = still(tmp_path / "t.png")
    table = bake_table(colour_filter(LOOK))
    cube = tmp_path / "bgr.cube"
    cube.write_text(cube_text(np.ascontiguousarray(np.transpose(table, (2, 1, 0, 3))), "wrong"))
    assert np.abs(_rgb24(img, colour_filter(LOOK)) - _rgb24(img, f"lut3d=file={cube}")).mean() > 10


@needs_ffmpeg
def test_read_cube_roundtrips_a_bake(tmp_path: Path):
    table = bake_table("format=gbrp16le,curves=preset=lighter")
    (tmp_path / "x.cube").write_text(cube_text(table, "x"))
    assert np.abs(read_cube(tmp_path / "x.cube") - table).max() < 1e-6
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_lut.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.lut'`

- [ ] **Step 4: Implement `editz/lut.py`**

Create `editz/lut.py`:

```python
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
    """Parse a 3D .cube (domain 0..1) into table[b, g, r]."""
    size = None
    rows: list[tuple[float, float, float]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("TITLE"):
            continue
        key, *rest = line.split()
        if key == "LUT_3D_SIZE":
            size = int(rest[0])
        elif key == "LUT_1D_SIZE":
            raise CubeError("1D LUTs are not supported")
        elif key in ("DOMAIN_MIN", "DOMAIN_MAX"):
            want = [0.0] * 3 if key == "DOMAIN_MIN" else [1.0] * 3
            if [float(v) for v in rest] != want:
                raise CubeError(f"line {lineno}: only the 0..1 domain is supported")
        else:
            try:
                r, g, b = (float(v) for v in line.split())
            except ValueError as e:
                raise CubeError(f"line {lineno}: expected 'R G B', got {raw!r}") from e
            rows.append((r, g, b))
    if size is None or not 2 <= size <= 256:
        raise CubeError("missing or invalid LUT_3D_SIZE")
    if len(rows) != size**3:
        raise CubeError(f"expected {size ** 3} entries for LUT_3D_SIZE {size}, got {len(rows)}")
    return np.array(rows, dtype=np.float64).reshape(size, size, size, 3)


def read_cube(path: Path) -> np.ndarray:
    try:
        return parse_cube(path.read_text())
    except OSError as e:
        raise CubeError(f"cannot read {path}: {e}") from e


def table_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Mean absolute difference between two LUT tables, in 0..255 units (inf when sizes differ)."""
    if a.shape != b.shape:
        return math.inf
    return float(np.abs(a - b).mean() * 255.0)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_lut.py -q`
Expected: PASS (`15 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/lut.py tests/test_lut.py
git commit -m "feat: bake 33^3 LUTs from look chains; .cube read/write"
```

---

### Task 5: The look library: staged publish, listing, near-duplicates

**Files:**
- Create: `editz/library.py`
- Test: `tests/test_library.py`

- [ ] **Step 1: Decisions**

- Layout: `luts/<name>.cube`, `luts/<name>.json` (`Entry`: the full `Look`, `lut_size`, `cube` file name, `cube_sha256`, the baked `filter`), `luts/<name>.thumb.png`, plus `luts/.lock`.
- **No partial pairs.** Two files can't be renamed atomically together, so the `.json` is the commit point: both are written to temp names (fsynced), the `.cube` is renamed first, the `.json` last, and the `.json` records the `.cube`'s sha256. Readers verify that sha, so an interrupted publish leaves at worst an orphan `.cube` or a mismatched pair; `list_entries` reports both under `broken` and never lists or applies them. Publishes are serialised with `flock` on `luts/.lock`.
- **Path containment** (2a's `source_dir` rule): names are validated slugs and every path must be a plain file directly in the library folder; symlinks are refused.
- **Names are unique**: publishing over an existing name needs `replace=True` (`--replace`). A replace drops the stale thumbnail.
- **Near-duplicate = same look**: before publishing, `bake_look` compares the new table with every valid entry; the closest one within the threshold whose grain (±1) and vignette (±0.05) also match is reused (`reused=True`, with its distance) instead of creating a file. `dedupe=False` (`--no-dedupe`) skips the check.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_library.py`:

```python
import os
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from images import needs_ffmpeg

from editz.library import (
    Entry, LibraryError, bake_look, cube_path, entry_paths, find_duplicate, list_entries, load_entry, publish,
)
from editz.looks import Colour, Curves, Eq, Finish, Look
from editz.lut import identity_grid

NOW = datetime(2026, 10, 18, tzinfo=UTC)


def _table(offset: float = 0.0) -> np.ndarray:
    return np.clip(identity_grid(5).reshape(5, 5, 5, 3) + offset, 0, 1)


def test_entry_paths_contain_names(tmp_path: Path):
    cube, js, thumb = entry_paths(tmp_path, "warm-film")
    assert (cube.name, js.name, thumb.name) == ("warm-film.cube", "warm-film.json", "warm-film.thumb.png")
    assert cube.parent == tmp_path.resolve()
    for bad in ("../x", "a/b", "Warm", ".hidden", ""):
        with pytest.raises(LibraryError):
            entry_paths(tmp_path, bad)


def test_entry_paths_refuse_symlinks(tmp_path: Path):
    (tmp_path / "elsewhere.cube").write_text("x")
    os.symlink(tmp_path / "elsewhere.cube", tmp_path / "evil.cube")
    with pytest.raises(LibraryError, match="symlink"):
        entry_paths(tmp_path, "evil")


def test_publish_and_load(tmp_path: Path):
    look = Look(name="warm", tags=["warm"], created_at=NOW)
    entry = publish(tmp_path, look, _table(), "null")
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock", "warm.cube", "warm.json"]
    assert load_entry(tmp_path, "warm") == entry
    assert cube_path(tmp_path, "warm") == tmp_path.resolve() / "warm.cube"
    assert [e.look.name for e in list_entries(tmp_path).entries] == ["warm"]
    with pytest.raises(LibraryError, match="already exists"):
        publish(tmp_path, look, _table(), "null")
    publish(tmp_path, look, _table(0.1), "null", replace=True)
    assert load_entry(tmp_path, "warm").cube_sha256 != entry.cube_sha256


def test_broken_entries_are_reported_not_listed(tmp_path: Path):
    publish(tmp_path, Look(name="good"), _table(), "null")
    publish(tmp_path, Look(name="tampered"), _table(), "null")
    (tmp_path / "tampered.cube").write_text((tmp_path / "tampered.cube").read_text() + "0 0 0\n")
    (tmp_path / "orphan.cube").write_text("LUT_3D_SIZE 2\n")
    (tmp_path / "junk.json").write_text("{")
    listing = list_entries(tmp_path)
    assert [e.look.name for e in listing.entries] == ["good"]
    assert len(listing.broken) == 3
    assert any("orphan.cube: no matching .json" in b for b in listing.broken)
    assert any("tampered.json" in b and "sha256" in b for b in listing.broken)
    with pytest.raises(LibraryError, match="sha256"):
        load_entry(tmp_path, "tampered")
    with pytest.raises(LibraryError, match="no look 'nope'.*known: good"):
        load_entry(tmp_path, "nope")


def test_failed_publish_leaves_no_temp_files(tmp_path: Path, monkeypatch):
    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("editz.library.os.replace", boom)
    with pytest.raises(OSError):
        publish(tmp_path, Look(name="x"), _table(), "null")
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock"]


def test_find_duplicate_needs_close_lut_and_same_finish(tmp_path: Path):
    publish(tmp_path, Look(name="base", finish=Finish(grain=10)), _table(), "null")
    assert find_duplicate(tmp_path, _table(0.5 / 255), Finish(grain=10), 1.0)[0].look.name == "base"
    assert find_duplicate(tmp_path, _table(0.5 / 255), Finish(grain=10), 0.1) is None
    assert find_duplicate(tmp_path, _table(), Finish(grain=20), 1.0) is None


def test_entry_model_rejects_unknown_keys():
    with pytest.raises(ValueError):
        Entry.model_validate({"look": {"name": "x"}, "cube": "x.cube", "cube_sha256": "0", "filter": "", "x": 1})


@needs_ffmpeg
def test_bake_look_reuses_near_duplicates(tmp_path: Path):
    a = bake_look(tmp_path, Look(name="punchy", colour=Colour(eq=Eq(contrast=1.2))), threshold=1.0, now=NOW)
    assert not a.reused and a.entry.look.created_at == NOW
    assert a.entry.filter == "format=yuv444p,eq=brightness=0:contrast=1.2:saturation=1:gamma=1"
    b = bake_look(tmp_path, Look(name="punchy-2", colour=Colour(eq=Eq(contrast=1.21))), threshold=1.0)
    assert b.reused and b.entry.look.name == "punchy" and b.distance < 1.0
    c = bake_look(tmp_path, Look(name="vintage", colour=Colour(curves=Curves(preset="vintage"))), threshold=1.0)
    assert not c.reused
    assert sorted(e.look.name for e in list_entries(tmp_path).entries) == ["punchy", "vintage"]
    d = bake_look(tmp_path, Look(name="punchy-3", colour=Colour(eq=Eq(contrast=1.21))), threshold=1.0, dedupe=False)
    assert not d.reused and d.entry.look.name == "punchy-3"
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_library.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.library'`

- [ ] **Step 4: Implement `editz/library.py`**

Create `editz/library.py`:

```python
"""The look library: luts/<name>.cube + luts/<name>.json (+ luts/<name>.thumb.png).

Safety rules (same as Plan 2a's caches):
- Names are slugs (looks.validate_look_name) and every path is checked to be a plain file directly inside
  the library folder, never a symlink.
- Publishing writes both files to temp names first, then renames the .cube and finally the .json. The .json is
  the commit point and records the .cube's sha256, so a crash can leave at worst an orphan .cube or a .json
  whose sha doesn't match; both are reported as broken and never listed or used as looks.
- One publish at a time (flock on luts/.lock), so two bakes can't interleave their pairs.
"""
import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, ValidationError

from editz.looks import Finish, Look, colour_filter, validate_look_name
from editz.lut import LUT_SIZE, CubeError, bake_table, cube_text, parse_cube, sha256_text, table_distance
from editz.raster import BytesRunner, run_bytes


class LibraryError(Exception):
    pass


class Entry(BaseModel):
    """luts/<name>.json"""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    look: Look
    lut_size: int = LUT_SIZE
    cube: str  # file name inside the library
    cube_sha256: str
    filter: str  # the colour chain that was baked


@dataclass
class Listing:
    entries: list[Entry] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)  # "<file>: why"


@dataclass
class BakeResult:
    entry: Entry
    reused: bool
    distance: float | None = None  # to the reused entry, in 0..255 units


def _plain_child(root: Path, name: str) -> Path:
    path = root / name
    if os.path.islink(path):
        raise LibraryError(f"{path} is a symlink; refusing to use it")
    if path.exists() and not path.is_file():
        raise LibraryError(f"{path} is not a regular file")
    return path


def entry_paths(root: Path, name: str) -> tuple[Path, Path, Path]:
    """(cube, json, thumbnail) for a look name, after validating the name and the paths."""
    try:
        validate_look_name(name)
    except ValueError as e:
        raise LibraryError(str(e)) from e
    root = root.resolve()
    return (_plain_child(root, f"{name}.cube"), _plain_child(root, f"{name}.json"),
            _plain_child(root, f"{name}.thumb.png"))


def _read_entry(root: Path, json_path: Path) -> tuple[Entry, np.ndarray]:
    """Load and verify one entry (json valid, cube present and matching its recorded sha256)."""
    try:
        entry = Entry.model_validate_json(json_path.read_text())
    except (OSError, ValidationError, ValueError) as e:
        raise LibraryError(f"{json_path.name}: unreadable entry ({str(e).splitlines()[0]})") from e
    name = json_path.name.removesuffix(".json")
    if entry.look.name != name or entry.cube != f"{name}.cube":
        raise LibraryError(f"{json_path.name}: names inside don't match the file name")
    cube_path, _, _ = entry_paths(root, name)
    try:
        text = cube_path.read_text()
    except OSError as e:
        raise LibraryError(f"{json_path.name}: its cube {entry.cube} is missing") from e
    if sha256_text(text) != entry.cube_sha256:
        raise LibraryError(f"{json_path.name}: {entry.cube} doesn't match the recorded sha256 (interrupted write?)")
    try:
        return entry, parse_cube(text)
    except CubeError as e:
        raise LibraryError(f"{entry.cube}: {e}") from e


def _iter(root: Path) -> Iterator[tuple[Entry | None, np.ndarray | None, str | None]]:
    if not root.is_dir():
        return
    names = sorted(p.name for p in root.iterdir() if not p.name.startswith("."))
    jsons = {n.removesuffix(".json") for n in names if n.endswith(".json")}
    for n in names:
        if n.endswith(".cube") and n.removesuffix(".cube") not in jsons:
            yield None, None, f"{n}: no matching .json (interrupted bake?)"
    for stem in sorted(jsons):
        try:
            entry, table = _read_entry(root, entry_paths(root, stem)[1])
        except LibraryError as e:
            yield None, None, str(e)
            continue
        yield entry, table, None


def list_entries(root: Path) -> Listing:
    listing = Listing()
    for entry, _, problem in _iter(root):
        if entry is not None:
            listing.entries.append(entry)
        else:
            listing.broken.append(problem)
    return listing


def load_entry(root: Path, name: str) -> Entry:
    _, json_path, _ = entry_paths(root, name)
    if not json_path.is_file():
        known = ", ".join(e.look.name for e in list_entries(root).entries) or "none"
        raise LibraryError(f"no look {name!r} in {root} (known: {known})")
    return _read_entry(root, json_path)[0]


def cube_path(root: Path, name: str) -> Path:
    """The verified .cube of a library look."""
    load_entry(root, name)
    return entry_paths(root, name)[0]


def finish_matches(a: Finish, b: Finish) -> bool:
    return abs(a.grain - b.grain) <= 1 and abs(a.vignette - b.vignette) <= 0.05


def find_duplicate(root: Path, table: np.ndarray, finish: Finish, threshold: float) -> tuple[Entry, float] | None:
    """The closest library entry whose LUT is within `threshold` and whose grain/vignette match."""
    best: tuple[Entry, float] | None = None
    for entry, other, _ in _iter(root):
        if entry is None or not finish_matches(entry.look.finish, finish):
            continue
        d = table_distance(table, other)
        if d <= threshold and (best is None or d < best[1]):
            best = (entry, d)
    return best


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _stage(root: Path, final: Path, text: str) -> Path:
    fd, tmp = tempfile.mkstemp(dir=root, prefix=f".{final.name}.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
        os.fchmod(f.fileno(), 0o644)
    return Path(tmp)


def publish(root: Path, look: Look, table: np.ndarray, filters: str, replace: bool = False) -> Entry:
    """Write luts/<name>.cube + .json as one unit (see the module docstring)."""
    with _locked(root):
        cube, json_path, thumb = entry_paths(root, look.name)
        if (json_path.exists() or cube.exists()) and not replace:
            raise LibraryError(f"a look named {look.name!r} already exists in {root}; pick another name or "
                               "pass --replace")
        text = cube_text(table, look.name)
        entry = Entry(look=look, lut_size=table.shape[0], cube=cube.name, cube_sha256=sha256_text(text),
                      filter=filters)
        staged: list[Path] = []
        try:
            staged.append(_stage(root, cube, text))
            staged.append(_stage(root, json_path, json.dumps(entry.model_dump(mode="json"), indent=2,
                                                             sort_keys=True) + "\n"))
            os.replace(staged[0], cube)
            os.replace(staged[1], json_path)
        finally:
            for p in staged:
                p.unlink(missing_ok=True)
        thumb.unlink(missing_ok=True)  # stale after a replace; `editz looks thumb` re-renders it
        return entry


def bake_look(
    root: Path,
    look: Look,
    threshold: float,
    dedupe: bool = True,
    replace: bool = False,
    run: BytesRunner = run_bytes,
    now: datetime | None = None,
) -> BakeResult:
    """Bake the look's colour chain to a 33^3 table; reuse a near-duplicate entry, else publish a new one."""
    filters = colour_filter(look.colour)
    table = bake_table(filters, run=run)
    if dedupe:
        dup = find_duplicate(root, table, look.finish, threshold)
        if dup is not None and dup[0].look.name != look.name:
            return BakeResult(dup[0], reused=True, distance=dup[1])
    stamped = look.model_copy(update={"created_at": look.created_at or now or datetime.now(UTC)})
    return BakeResult(publish(root, stamped, table, filters, replace=replace), reused=False)
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_library.py -q`
Expected: PASS (`8 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/library.py tests/test_library.py
git commit -m "feat: LUT library with staged publish and near-duplicate reuse"
```

---

### Task 6: Applying looks: grade-preview, thumbnails, grade

**Files:**
- Create: `editz/grade.py`
- Test: `tests/test_grade.py`

- [ ] **Step 1: Decisions**

- One look application everywhere: `lut3d=file=<cube>` then `finish_filter` (grain, vignette). `grade_preview` and `grade` share `look_filter`, and a test checks that previewing a still and grading the same still give **identical pixels**.
- `grade-preview` order: geometry (an optional flat view of an equirect frame, or cover-scale to `--size`) → approximate base colour → look. Geometry first is what the real pipeline does (stitch bakes base colour into the equirect, reframe, then grade); base colour is per-pixel so its order relative to the view doesn't matter, except `definition` (unsharp), which is an approximation anyway.
- Flat views: `flat_view_filter(yaw, pitch, fov, w, h)` emits the same `v360=e:flat:…` string as Plan 2b's `View.v360()` (fov horizontal, v_fov from the aspect). When 2b lands, `grade.py` can import `View` instead; nothing else changes.
- Stills from a project: `stitched_still(project, key, frame=, at=)` uses 2a's `cached_result` (only complete entries) and `frame_map` (source frame index → file); an imported Studio clip (`kind: video`) is seeked with `at`.
- `grade` takes an image (→ image), a video (→ H.264 `-crf 16 -preset medium`, yuv420p, audio copied, `+faststart`) or a folder of frames (a `stitched/<key>/` entry in its recorded order, else natural name order) → video at `--fps`. Frames are symlinked as `%06d.<ext>` in a temp dir so ffmpeg's image2 demuxer reads them in exactly that order. Outputs are atomic (`render_to`).
- Determinism: a test grades the same clip twice and compares `framemd5` of the decoded output (equal), and with another seed (different).
- Thumbnails (320×180) render on `[looks] reference_still` or a built-in synthetic card (deterministic four-colour gradient over a grey ramp).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_grade.py`:

```python
import json
from pathlib import Path

import numpy as np
import pytest
from images import clip, flat, frames, needs_ffmpeg, still

from editz.fsutil import write_json
from editz.grade import (
    AppliedLook, GradeError, cover_filter, flat_view_filter, grade, grade_preview, look_filter, sequence_files,
    stitched_still, thumbnail,
)
from editz.looks import Colour, Eq, Finish, colour_filter
from editz.lut import bake_table, cube_text
from editz.project import create_project
from editz.raster import ffmpeg_argv, image_size, read_rgb, run_ff
from editz.stitch import ColorParams


def _cube(tmp_path: Path, colour: Colour) -> Path:
    path = tmp_path / "look.cube"
    path.write_text(cube_text(bake_table(colour_filter(colour)), "look"))
    return path


def _project_with_entry(tmp_path: Path, kind: str = "frames"):
    card = tmp_path / "card"
    card.mkdir()
    (card / "VID_20261012_101500_00_007.insv").write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [card])
    entry = project.stitched_dir / "abc123"
    if kind == "frames":
        frames(entry / "frames", count=3)
        files = ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg"]
        write_json(entry / "result.json", {"ok": True, "kind": "frames", "key": "abc123", "frames": 3, "files": files,
                                           "frame_map": [{"file": f, "frame": 50 + i} for i, f in enumerate(files)]})
    else:
        entry.mkdir(parents=True)
        clip(entry / "clip.mp4")
        write_json(entry / "result.json", {"ok": True, "kind": "video", "key": "abc123", "file": "clip.mp4"})
    return project


def test_filters():
    assert flat_view_filter(10, -5, 90, 640, 360) == "v360=e:flat:yaw=10:pitch=-5:h_fov=90:v_fov=58.7155:w=640:h=360"
    assert cover_filter(1080, 1920) == ("scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                                        "crop=1080:1920")
    look = AppliedLook("warm", Path("/l/warm.cube"), Finish(grain=8), seed=3)
    assert look_filter(look) == "lut3d=file=/l/warm.cube,format=yuv444p,noise=c0s=8:c0f=t+u:all_seed=3"
    assert look_filter(None) == ""


@needs_ffmpeg
def test_stitched_still_frames(tmp_path: Path):
    project = _project_with_entry(tmp_path)
    path, seek = stitched_still(project, "abc123")
    assert (path.name, seek) == ("frame_1.jpg", None)
    assert stitched_still(project, "abc123", frame=52)[0].name == "frame_3.jpg"
    with pytest.raises(GradeError, match="no source frame 7 \\(have 50..52\\)"):
        stitched_still(project, "abc123", frame=7)
    with pytest.raises(GradeError, match="--frame"):
        stitched_still(project, "abc123", at=1.0)
    with pytest.raises(GradeError, match="no complete stitched entry"):
        stitched_still(project, "nope")


@needs_ffmpeg
def test_stitched_still_imported_clip(tmp_path: Path):
    path, seek = stitched_still(_project_with_entry(tmp_path, "video"), "abc123", at=0.5)
    assert (path.name, seek) == ("clip.mp4", 0.5)


@needs_ffmpeg
def test_grade_preview_look_matches_grade(tmp_path: Path):
    """preview == final: the preview of a still is exactly what grade writes for that still."""
    src = still(tmp_path / "s.png")
    look = AppliedLook("punchy", _cube(tmp_path, Colour(eq=Eq(contrast=1.3))), Finish(grain=10, vignette=0.4), seed=5)
    report = grade_preview(src, tmp_path / "p.png", look=look)
    assert report["look"] == "punchy" and report["base_approximation"] is False and "note" not in report
    grade(src, tmp_path / "g.png", look)
    a, b = read_rgb(tmp_path / "p.png", 320, 180), read_rgb(tmp_path / "g.png", 320, 180)
    assert np.array_equal(a, b)
    assert np.abs(a - read_rgb(src, 320, 180)).mean() > 0.02


@needs_ffmpeg
def test_grade_preview_base_view_and_size(tmp_path: Path):
    src = still(tmp_path / "eq.png", width=512, height=256)
    report = grade_preview(src, tmp_path / "v.png", base=ColorParams(exposure=-60), view=(30, 0, 90), size=(90, 160))
    assert report["base_approximation"] is True and "approximation" in report["note"]
    assert image_size(tmp_path / "v.png") == (90, 160)
    grade_preview(src, tmp_path / "c.png", size=(90, 160))
    assert read_rgb(tmp_path / "v.png", 9, 16).mean() < read_rgb(tmp_path / "c.png", 9, 16).mean()


@needs_ffmpeg
def test_thumbnail_on_card_and_reference(tmp_path: Path):
    look = AppliedLook("x", _cube(tmp_path, Colour(eq=Eq(brightness=0.2))), Finish(), seed=1)
    assert image_size(thumbnail(look, tmp_path / "t.png")) == (320, 180)
    ref = flat(tmp_path / "ref.png", "0x404040", 64, 36)
    thumbnail(look, tmp_path / "r.png", reference=ref)
    assert read_rgb(tmp_path / "r.png", 4, 4).mean() > 0.3  # brighter than the 0x40 reference


@needs_ffmpeg
def test_grade_video_is_deterministic(tmp_path: Path):
    src = clip(tmp_path / "in.mp4")
    look = AppliedLook("g", _cube(tmp_path, Colour(eq=Eq(saturation=0.5))), Finish(grain=20), seed=11)
    grade(src, tmp_path / "a.mp4", look)
    grade(src, tmp_path / "b.mp4", look)
    md5 = lambda p: run_ff(ffmpeg_argv("-i", str(p), "-f", "framemd5", "-"))  # noqa: E731
    assert md5(tmp_path / "a.mp4") == md5(tmp_path / "b.mp4")
    other = AppliedLook("g", look.cube, look.finish, seed=12)
    grade(src, tmp_path / "c.mp4", other)
    assert md5(tmp_path / "a.mp4") != md5(tmp_path / "c.mp4")


@needs_ffmpeg
def test_grade_frame_sequence(tmp_path: Path):
    project = _project_with_entry(tmp_path)
    entry = project.stitched_dir / "abc123"
    assert [p.name for p in sequence_files(entry)] == ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg"]
    look = AppliedLook("g", _cube(tmp_path, Colour()), Finish(), seed=1)
    report = grade(entry, tmp_path / "seq.mp4", look, fps=10)
    assert report["frames"] == 3
    probe = run_ff(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                    "stream=nb_read_frames,width,height", "-of", "json", str(tmp_path / "seq.mp4")])
    stream = json.loads(probe)["streams"][0]
    assert (stream["width"], stream["height"], stream["nb_read_frames"]) == (128, 64, "3")


def test_grade_rejects_bad_targets(tmp_path: Path):
    look = AppliedLook("g", Path("/x.cube"), Finish(), seed=1)
    (tmp_path / "frames").mkdir()
    with pytest.raises(GradeError, match="must be .mp4"):
        grade(tmp_path / "in.mp4", tmp_path / "out.gif", look)
    with pytest.raises(GradeError, match="grades to a video"):
        grade(tmp_path / "frames", tmp_path / "out.png", look)
    with pytest.raises(GradeError, match="no image frames"):
        grade(tmp_path / "frames", tmp_path / "out.mp4", look)
    with pytest.raises(GradeError, match="not an image"):
        grade(tmp_path / "notes.txt", tmp_path / "out.mp4", look)
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_grade.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.grade'`

- [ ] **Step 4: Implement `editz/grade.py`**

Create `editz/grade.py`:

```python
"""Apply looks: grade-preview (one still, for the Colorist), looks thumbnails, and grade (video or frames).

A look is always applied the same way: the baked .cube through `lut3d`, then grain and vignette
(looks.finish_filter). grade-preview applies an unsaved look by baking it to a temporary .cube first, so a
preview is pixel-for-pixel what `editz grade` will produce.
"""
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from editz.looks import Finish, base_colour_filter, finish_filter
from editz.project import Project, source_dir
from editz.raster import BytesRunner, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.stitch import ColorParams, cached_result

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp")
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".m4v")
GRADE_TIMEOUT = 6 * 3600
BASE_NOTE = ("base colour is an ffmpeg approximation of MediaSDK's params; the exact result exists only after "
             "stitch-frames")
# Thumbnail background when [looks] reference_still is unset: four-colour gradient + a grey ramp strip.
REFERENCE_CARD = (
    "gradients=s=640x300:c0=0x1b2a49:c1=0xf2c38b:c2=0xd1495b:c3=0x00798c:n=4:x0=0:y0=0:x1=640:y1=300:speed=0"
    ",format=rgb24[g];color=s=640x60,format=gray,geq=lum='X/W*255',format=rgb24[r];[g][r]vstack"
)


class GradeError(Exception):
    pass


@dataclass(frozen=True)
class AppliedLook:
    name: str
    cube: Path
    finish: Finish
    seed: int


def flat_view_filter(yaw: float, pitch: float, fov: float, width: int, height: int) -> str:
    """A flat (rectilinear) view of an equirect frame; fov is horizontal. Same string as Plan 2b's View.v360()."""
    v_fov = math.degrees(2 * math.atan(math.tan(math.radians(fov) / 2) * height / width))
    return f"v360=e:flat:yaw={yaw:g}:pitch={pitch:g}:h_fov={fov:g}:v_fov={v_fov:.4f}:w={width}:h={height}"


def cover_filter(width: int, height: int) -> str:
    """Scale to cover width x height, then centre-crop (no letterboxing)."""
    return f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}"


def look_filter(look: AppliedLook | None) -> str:
    if look is None:
        return ""
    return chain(f"lut3d=file={filter_path(look.cube)}", finish_filter(look.finish, look.seed))


def stitched_still(
    project: Project, key: str, frame: int | None = None, at: float | None = None
) -> tuple[Path, float | None]:
    """A still from stitched/<key>/: (image file, None) for a frame sequence (default: its first frame),
    or (clip.mp4, seek seconds) for an imported Studio export."""
    result = cached_result(project, key)
    if result is None:
        raise GradeError(f"no complete stitched entry {key!r} in {project.stitched_dir}")
    entry = source_dir(project.root, "stitched", key)
    if result.get("kind") == "video" or result.get("imported"):
        return entry / result["file"], at or 0.0
    if at is not None:
        raise GradeError(f"stitched/{key} is a frame sequence: pick a source frame with --frame, not --at")
    frame_map = result.get("frame_map") or [{"file": f, "frame": None} for f in result["files"]]
    if frame is None:
        return entry / "frames" / frame_map[0]["file"], None
    for item in frame_map:
        if item["frame"] == frame:
            return entry / "frames" / item["file"], None
    have = [m["frame"] for m in frame_map]
    raise GradeError(f"stitched/{key} has no source frame {frame} (have {have[0]}..{have[-1]})")


def preview_cmd(src: Path, out: Path, filters: str, seek: float | None = None) -> list[str]:
    pre = ["-ss", f"{seek:.3f}"] if seek else []
    return ffmpeg_argv(*pre, "-i", str(src), "-frames:v", "1", "-vf", chain(filters, "format=rgb24"),
                       "-update", "1", str(out))


def grade_preview(
    src: Path,
    out: Path,
    base: ColorParams | None = None,
    look: AppliedLook | None = None,
    view: tuple[float, float, float] | None = None,
    size: tuple[int, int] | None = None,
    seek: float | None = None,
    run: BytesRunner = run_bytes,
) -> dict:
    """Render one still: [flat view or cover-scale] -> approximate base colour -> look. Returns a report."""
    if view is not None:
        w, h = size or (1080, 1920)
        geometry = flat_view_filter(*view, w, h)
    else:
        geometry = cover_filter(*size) if size else ""
    base_f = base_colour_filter(base) if base is not None else ""
    filters = chain(geometry, base_f, look_filter(look))
    render_to(out, lambda tmp: preview_cmd(src, tmp, filters, seek), run)
    report = {"out": str(out), "source": str(src), "filter": filters, "look": look.name if look else None,
              "base_approximation": bool(base_f)}
    if base_f:
        report["note"] = BASE_NOTE
    return report


def thumbnail(look: AppliedLook, out: Path, reference: Path | None = None, run: BytesRunner = run_bytes) -> Path:
    """The look on the reference still (or the synthetic card), 320x180."""
    filters = chain(cover_filter(320, 180), look_filter(look), "format=rgb24")
    if reference is None:
        def cmd(tmp: Path) -> list[str]:
            return ffmpeg_argv("-f", "lavfi", "-i", f"{REFERENCE_CARD},{filters}", "-frames:v", "1",
                               "-update", "1", str(tmp))
    else:
        def cmd(tmp: Path) -> list[str]:
            return ffmpeg_argv("-i", str(reference), "-frames:v", "1", "-vf", filters, "-update", "1", str(tmp))
    return render_to(out, cmd, run)


def _natural(name: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.lower())]


def sequence_files(folder: Path) -> list[Path]:
    """Frames of a sequence in order: a stitched/<key>/ entry's recorded order, else natural name order."""
    if (folder / "result.json").is_file() and (folder / "frames").is_dir():
        result = json.loads((folder / "result.json").read_text())
        files = [folder / "frames" / f for f in result.get("files", [])]
    else:
        files = sorted((p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS), key=lambda p: _natural(p.name))
    if not files:
        raise GradeError(f"no image frames in {folder}")
    return files


def grade_cmd(src: Path, out: Path, filters: str, fps: float | None, has_audio_maps: bool) -> list[str]:
    inp = ["-framerate", f"{fps:g}", "-i", str(src)] if fps else ["-i", str(src)]
    if out.suffix.lower() in IMAGE_EXTS:
        return ffmpeg_argv(*inp, "-frames:v", "1", "-vf", chain(filters, "format=rgb24"), "-update", "1", str(out))
    maps = ["-map", "0:v:0", "-map", "0:a?", "-c:a", "copy"] if has_audio_maps else ["-map", "0:v:0"]
    return ffmpeg_argv(*inp, *maps, "-vf", chain(filters, "format=yuv420p"), "-c:v", "libx264", "-preset", "medium",
                       "-crf", "16", "-movflags", "+faststart", "-f", "mp4" if out.suffix.lower() != ".mov" else "mov",
                       str(out))


def grade(src: Path, out: Path, look: AppliedLook, fps: float = 30.0, run: BytesRunner = run_bytes) -> dict:
    """Apply the look to an image, a video or a folder of frames (-> H.264 at `fps`). Atomic output."""
    filters = look_filter(look)
    if out.suffix.lower() not in IMAGE_EXTS + (".mp4", ".mov"):
        raise GradeError(f"{out}: output must be .mp4, .mov or an image")
    if src.is_dir():
        if out.suffix.lower() in IMAGE_EXTS:
            raise GradeError("a frame folder grades to a video (.mp4/.mov), not an image")
        files = sequence_files(src)
        with tempfile.TemporaryDirectory(prefix="editz-seq-") as tmpdir:
            ext = files[0].suffix.lower()
            for i, f in enumerate(files):
                if f.suffix.lower() != ext:
                    raise GradeError(f"mixed frame types in {src}: {files[0].name} and {f.name}")
                os.symlink(f.resolve(), Path(tmpdir) / f"{i:06d}{ext}")
            pattern = Path(tmpdir) / f"%06d{ext}"
            render_to(out, lambda tmp: grade_cmd(pattern, tmp, filters, fps, False), run, timeout=GRADE_TIMEOUT)
        frames = len(files)
    elif src.suffix.lower() in IMAGE_EXTS + VIDEO_EXTS:
        video_in = src.suffix.lower() in VIDEO_EXTS
        if video_in and out.suffix.lower() in IMAGE_EXTS:
            raise GradeError("grade a video to .mp4/.mov; use grade-preview for a still")
        render_to(out, lambda tmp: grade_cmd(src, tmp, filters, None, video_in), run, timeout=GRADE_TIMEOUT)
        frames = None
    else:
        raise GradeError(f"{src}: not an image, a video or a folder of frames")
    return {"out": str(out), "source": str(src), "look": look.name, "seed": look.seed, "filter": filters,
            "frames": frames}
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_grade.py -q`
Expected: PASS (`9 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/grade.py tests/test_grade.py
git commit -m "feat: grade-preview, look thumbnails and grade for video/frames"
```

---

### Task 7: `editz bake-lut`, `editz looks`, `editz grade-preview`, `editz grade`

**Files:**
- Modify: `editz/cli.py` (imports; new commands appended)
- Test: `tests/test_cli_looks.py`

- [ ] **Step 1: Decisions**

- `bake-lut <look.json>`: `--name`, `--tag` (repeatable), `--project`/`--reel` (recorded as the source), `--replace`, `--no-dedupe`, `--json`. A good bake also renders the thumbnail; a thumbnail failure only warns.
- `looks [--json]` lists valid entries (name, tags, created, thumbnail path, grain, vignette) and prints broken ones to stderr; `looks thumb <name> [--reference still]` re-renders a thumbnail.
- `grade-preview` and `grade` are agent tools: they print one JSON object. A look is `--look <library name>` or `--look-file <unsaved look.json>` (baked to a temporary `.cube`, deleted afterwards; a file without a `name` is called `preview`). `--seed` overrides the grain seed (default `look_seed(name)`).
- `grade-preview` takes an IMAGE or `--project P --stitched KEY [--frame N | --at S]`, plus `--base colour.json` (2a's `ColorParams`), `--view yaw,pitch,fov` (fov 10–170) and `--size WxH`.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_cli_looks.py`:

```python
import json
from pathlib import Path

from images import clip, needs_ffmpeg, still
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.raster import image_size

runner = CliRunner()
WARM = {"name": "warm-film", "tags": ["warm", "film"],
        "colour": {"eq": {"contrast": 1.1, "saturation": 1.15}, "colorbalance": {"highlights": {"r": 0.05}}},
        "finish": {"grain": 8, "vignette": 0.4}}


def _look_file(tmp_path: Path, data: dict, name: str = "look.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(data))
    return p


def _luts() -> Path:
    return config_mod.REPO_ROOT / "luts"


@needs_ffmpeg
def test_bake_list_and_thumb(tmp_path: Path):
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, WARM)), "--project", "trip", "--reel", "1"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("baked warm-film: ")
    assert sorted(p.name for p in _luts().iterdir()) == [".lock", "warm-film.cube", "warm-film.json",
                                                         "warm-film.thumb.png"]
    entry = json.loads((_luts() / "warm-film.json").read_text())
    assert entry["look"]["source"] == {"project": "trip", "reel": 1}
    assert entry["look"]["created_at"]
    listed = json.loads(runner.invoke(app, ["looks", "--json"]).output)
    assert [(r["name"], r["tags"], r["grain"]) for r in listed["looks"]] == [("warm-film", ["warm", "film"], 8)]
    assert listed["looks"][0]["thumbnail"].endswith("warm-film.thumb.png")
    human = runner.invoke(app, ["looks"])
    assert "warm-film" in human.output and "[warm, film]" in human.output
    (_luts() / "warm-film.thumb.png").unlink()
    result = runner.invoke(app, ["looks", "thumb", "warm-film"])
    assert result.exit_code == 0, result.output
    assert image_size(_luts() / "warm-film.thumb.png") == (320, 180)


@needs_ffmpeg
def test_bake_reuses_near_duplicate_and_refuses_taken_names(tmp_path: Path):
    assert runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, WARM))]).exit_code == 0
    near = {**WARM, "colour": {**WARM["colour"], "eq": {"contrast": 1.105, "saturation": 1.15}}}
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, near)), "--name", "warm-2", "--json"])
    out = json.loads(result.output)
    assert (out["name"], out["reused"]) == ("warm-film", True) and out["distance"] < 1.0
    other = {**WARM, "colour": {"curves": {"preset": "vintage"}}}
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, other))])
    assert result.exit_code == 1 and "already exists" in result.output
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, other)), "--replace"])
    assert result.exit_code == 0, result.output


def test_bake_rejects_bad_look_files(tmp_path: Path):
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, {**WARM, "name": "../evil"}))])
    assert result.exit_code == 1 and "invalid look file" in result.output and "name" in result.output
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, {**WARM, "colour": {"eq": {"contrast": 9}}}))])
    assert result.exit_code == 1 and "colour.eq.contrast" in result.output
    result = runner.invoke(app, ["bake-lut", str(tmp_path / "missing.json")])
    assert result.exit_code == 1 and "cannot read look file" in result.output


def test_looks_empty_and_unknown(tmp_path: Path):
    assert "no looks in" in runner.invoke(app, ["looks"]).output
    result = runner.invoke(app, ["looks", "thumb", "nope"])
    assert result.exit_code == 1 and "no look 'nope'" in result.output


@needs_ffmpeg
def test_grade_preview_cli(tmp_path: Path):
    src = still(tmp_path / "s.png")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"exposure": 20, "warmth": 30}))
    result = runner.invoke(app, ["grade-preview", str(src), "--out", str(tmp_path / "p.png"), "--base", str(base),
                                 "--look-file", str(_look_file(tmp_path, WARM)), "--view", "0,0,90",
                                 "--size", "90x160"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["look"] == "warm-film" and report["base_approximation"] is True
    assert image_size(tmp_path / "p.png") == (90, 160)
    assert not list(tmp_path.glob("**/look.cube"))  # the temporary cube is gone
    result = runner.invoke(app, ["grade-preview", str(src), "--view", "0,0,200"])
    assert result.exit_code == 2 and "fov" in result.output


def test_grade_preview_needs_a_source():
    result = runner.invoke(app, ["grade-preview"])
    assert result.exit_code == 1 and "give an IMAGE" in result.output
    result = runner.invoke(app, ["grade-preview", "x.png", "--project", "trip", "--stitched", "k"])
    assert result.exit_code == 1 and "no IMAGE argument" in result.output


@needs_ffmpeg
def test_grade_cli(tmp_path: Path):
    assert runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, WARM))]).exit_code == 0
    src = clip(tmp_path / "in.mp4")
    result = runner.invoke(app, ["grade", str(src), "--look", "warm-film", "--out", str(tmp_path / "o.mp4")])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["look"] == "warm-film" and report["seed"] >= 0 and "lut3d=file=" in report["filter"]
    assert image_size(tmp_path / "o.mp4") == (160, 90)
    result = runner.invoke(app, ["grade", str(src), "--out", str(tmp_path / "o.mp4")])
    assert result.exit_code == 1 and "--look" in result.output
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_looks.py -q`
Expected: FAIL (`7 failed`): the commands don't exist yet, so typer answers `No such command 'bake-lut'` with exit code 2.

- [ ] **Step 4: Update the imports**

In `editz/cli.py`, replace the import block (everything above `app = typer.Typer(...)`):

```python
import tomllib
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.config import Config, SdkConfig, find_config_path, load_config, projects_root
from editz.doctor import run_checks
from editz.import_stitched import import_stitched
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project, relink as relink_sources
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
from editz.stitch import StitchError, StitchJob, parse_jobs, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
```

with:

```python
import json
import re
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.config import Config, SdkConfig, find_config_path, load_config, luts_root, projects_root
from editz.doctor import run_checks
from editz.grade import AppliedLook, GradeError, grade, grade_preview, stitched_still, thumbnail
from editz.import_stitched import import_stitched
from editz.library import LibraryError, bake_look, cube_path, entry_paths, list_entries, load_entry
from editz.looks import Look, colour_filter, look_seed
from editz.lut import bake_table, cube_text
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project, relink as relink_sources
from editz.raster import RasterError
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
from editz.stitch import ColorParams, StitchError, StitchJob, parse_jobs, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
```

- [ ] **Step 5: Append the commands to `editz/cli.py`**

```python
# ---- Looks and the LUT library (Plan 2c) -------------------------------------------------------------------

def _read_model(path: Path, model, what: str, overrides: dict | None = None):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise _fail(f"cannot read {what} {path}: {e}") from e
    if isinstance(data, dict) and overrides:
        data = {**data, **{k: v for k, v in overrides.items() if v is not None}}
    try:
        return model.model_validate(data)
    except ValidationError as e:
        err = e.errors()[0]
        raise _fail(f"invalid {what} {path}: {'.'.join(str(x) for x in err['loc'])}: {err['msg']}") from e


def _has_name(path: Path) -> bool:
    try:
        return isinstance(data := json.loads(path.read_text()), dict) and "name" in data
    except (OSError, ValueError):
        return True  # let _read_model report the problem


@contextmanager
def _applied_look(
    cfg: Config, name: str | None, look_file: Path | None, seed: int | None
) -> Iterator[AppliedLook | None]:
    """A library look by name, or an unsaved look file baked to a temporary .cube (deleted afterwards)."""
    if name and look_file:
        raise _fail("give --look or --look-file, not both")
    if name:
        try:
            entry = load_entry(luts_root(cfg), name)
            cube = cube_path(luts_root(cfg), name)
        except LibraryError as e:
            raise _fail(str(e)) from e
        yield AppliedLook(name, cube, entry.look.finish, look_seed(name) if seed is None else seed)
        return
    if look_file:
        look = _read_model(look_file, Look, "look file", None if _has_name(look_file) else {"name": "preview"})
        with tempfile.TemporaryDirectory(prefix="editz-look-") as tmp:
            cube = Path(tmp) / "look.cube"
            try:
                cube.write_text(cube_text(bake_table(colour_filter(look.colour)), look.name))
            except RasterError as e:
                raise _fail(str(e)) from e
            yield AppliedLook(look.name, cube, look.finish, look_seed(look.name) if seed is None else seed)
        return
    yield None


@app.command("bake-lut")
def bake_lut(
    look_file: Annotated[Path, typer.Argument(help="Look JSON (colour, finish, tags...).")],
    name: Annotated[str | None, typer.Option("--name", help="Library name (slug); overrides the file's name.")] = None,
    tag: Annotated[list[str] | None, typer.Option("--tag", help="Tag (repeatable); replaces the file's tags.")] = None,
    project_name: Annotated[str | None, typer.Option("--project", help="Source project (recorded).")] = None,
    reel: Annotated[int | None, typer.Option("--reel", help="Source reel, recorded in the entry.")] = None,
    replace: Annotated[bool, typer.Option("--replace", help="Overwrite an existing look of the same name.")] = False,
    no_dedupe: Annotated[bool, typer.Option("--no-dedupe", help="Save even if a near-identical look exists.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Bake a look's colour params to a 33^3 .cube and save it to the LUT library (luts/)."""
    cfg, _ = _load_config()
    overrides: dict = {"name": name, "tags": tag or None}
    if project_name or reel is not None:
        overrides["source"] = {"project": project_name, "reel": reel}
    look = _read_model(look_file, Look, "look file", overrides)
    root = luts_root(cfg)
    try:
        result = bake_look(root, look, cfg.looks.dedupe_threshold, dedupe=not no_dedupe, replace=replace)
    except (LibraryError, RasterError) as e:
        raise _fail(str(e)) from e
    entry = result.entry
    cube, _, thumb = entry_paths(root, entry.look.name)
    if not result.reused:
        try:
            thumbnail(AppliedLook(entry.look.name, cube, entry.look.finish, look_seed(entry.look.name)), thumb,
                      cfg.looks.reference_still)
        except RasterError as e:  # a missing thumbnail must not fail a good bake
            typer.echo(f"  ! thumbnail failed: {e}", err=True)
    if as_json:
        typer.echo(json.dumps({"name": entry.look.name, "reused": result.reused, "distance": result.distance,
                               "cube": str(cube), "thumbnail": str(thumb) if thumb.exists() else None}))
    elif result.reused:
        typer.echo(f"reused {entry.look.name} (near-duplicate of {look.name}, "
                   f"distance {result.distance:.2f}): {cube}")
    else:
        typer.echo(f"baked {entry.look.name}: {cube}")


looks_app = typer.Typer(invoke_without_command=True, no_args_is_help=False, add_completion=False)
app.add_typer(looks_app, name="looks", help="List the LUT library; `looks thumb <name>` renders a thumbnail.")


@looks_app.callback()
def looks_list(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Print the library as JSON.")] = False,
) -> None:
    """List the LUT library: name, tags, created, thumbnail."""
    if ctx.invoked_subcommand is not None:
        return
    cfg, _ = _load_config()
    root = luts_root(cfg)
    listing = list_entries(root)
    rows = []
    for e in listing.entries:
        _, _, thumb = entry_paths(root, e.look.name)
        rows.append({"name": e.look.name, "tags": e.look.tags,
                     "created_at": e.look.created_at.isoformat() if e.look.created_at else None,
                     "thumbnail": str(thumb) if thumb.exists() else None,
                     "grain": e.look.finish.grain, "vignette": e.look.finish.vignette})
    if as_json:
        typer.echo(json.dumps({"library": str(root), "looks": rows, "broken": listing.broken}))
    else:
        if not rows:
            typer.echo(f"no looks in {root}")
        for r in rows:
            created = (r["created_at"] or "-")[:10]
            typer.echo(f"{r['name']:<24} {created}  [{', '.join(r['tags'])}]  {r['thumbnail'] or '(no thumbnail)'}")
    for b in listing.broken:
        typer.echo(f"  ! {b}", err=True)


@looks_app.command("thumb")
def looks_thumb(
    name: Annotated[str, typer.Argument(help="Library look name.")],
    reference: Annotated[Path | None, typer.Option("--reference", help="Still to render on.")] = None,
) -> None:
    """(Re)render a look's thumbnail on a reference still -> luts/<name>.thumb.png."""
    cfg, _ = _load_config()
    root = luts_root(cfg)
    with _applied_look(cfg, name, None, None) as look:
        _, _, thumb = entry_paths(root, name)
        try:
            thumbnail(look, thumb, reference or cfg.looks.reference_still)
        except RasterError as e:
            raise _fail(str(e)) from e
    typer.echo(str(thumb))


def _parse_view(text: str | None) -> tuple[float, float, float] | None:
    if text is None:
        return None
    try:
        yaw, pitch, fov = (float(v) for v in text.split(","))
    except ValueError as e:
        raise typer.BadParameter("--view is yaw,pitch,fov in degrees, e.g. 30,-10,90") from e
    if not 10 <= fov <= 170:
        raise typer.BadParameter("--view fov must be within 10..170 degrees")
    return yaw, pitch, fov


def _parse_size(text: str | None) -> tuple[int, int] | None:
    if text is None:
        return None
    m = re.fullmatch(r"(\d+)x(\d+)", text)
    if not m or not (16 <= int(m[1]) <= 8192 and 16 <= int(m[2]) <= 8192):
        raise typer.BadParameter("--size looks like 1080x1920")
    return int(m[1]), int(m[2])


LookOpt = Annotated[str | None, typer.Option("--look", help="Library look name.")]
LookFileOpt = Annotated[Path | None, typer.Option("--look-file", help="Unsaved look JSON (baked on the fly).")]
SeedOpt = Annotated[int | None, typer.Option("--seed", help="Grain seed (default: derived from the look name).")]


@app.command("grade-preview")
def grade_preview_cmd(
    image: Annotated[Path | None, typer.Argument(help="Any still (or video: first frame).")] = None,
    out: Annotated[Path, typer.Option("--out", help="PNG to write.")] = Path("grade-preview.png"),
    project_name: Annotated[str | None, typer.Option("--project", help="Project for --stitched.")] = None,
    stitched: Annotated[str | None, typer.Option("--stitched", help="stitched/<key> entry to use.")] = None,
    frame: Annotated[int | None, typer.Option("--frame", help="Source frame index in that entry.")] = None,
    at: Annotated[float | None, typer.Option("--at", help="Seconds into an imported clip / video.")] = None,
    base: Annotated[Path | None, typer.Option("--base", help="MediaSDK ColorParams JSON (approximated).")] = None,
    look: LookOpt = None,
    look_file: LookFileOpt = None,
    view: Annotated[str | None, typer.Option("--view", help="yaw,pitch,fov flat view of an equirect still.")] = None,
    size: Annotated[str | None, typer.Option("--size", help="Output WxH (default: the still's size; 1080x1920 "
                                                            "with --view).")] = None,
    seed: SeedOpt = None,
) -> None:
    """Render a still with base colour (approximated) and/or a look -> PNG; prints a JSON report (agent tool)."""
    cfg, _ = _load_config()
    seek = at
    if stitched:
        if image is not None or not project_name:
            raise _fail("--stitched needs --project and no IMAGE argument")
        _, project = _project(project_name)
        try:
            image, seek = stitched_still(project, stitched, frame, at)
        except (GradeError, ProjectError) as e:
            raise _fail(str(e)) from e
    elif image is None:
        raise _fail("give an IMAGE or --project P --stitched KEY")
    base_params = _read_model(base, ColorParams, "base colour file") if base else None
    with _applied_look(cfg, look, look_file, seed) as applied:
        try:
            report = grade_preview(image, out, base=base_params, look=applied, view=_parse_view(view),
                                   size=_parse_size(size), seek=seek)
        except RasterError as e:
            raise _fail(str(e)) from e
    typer.echo(json.dumps(report))


@app.command("grade")
def grade_cmd(
    src: Annotated[Path, typer.Argument(help="Video, image, or folder of frames (e.g. stitched/<key>).")],
    out: Annotated[Path, typer.Option("--out", help=".mp4/.mov (or an image for an image input).")],
    look: LookOpt = None,
    look_file: LookFileOpt = None,
    seed: SeedOpt = None,
    fps: Annotated[float, typer.Option("--fps", help="Frame rate for a folder of frames.")] = 30.0,
) -> None:
    """Apply a look (LUT + grain + vignette) to a video, image or frame sequence."""
    cfg, _ = _load_config()
    if not look and not look_file:
        raise _fail("give --look NAME or --look-file FILE")
    with _applied_look(cfg, look, look_file, seed) as applied:
        try:
            report = grade(src, out, applied, fps=fps)
        except (GradeError, RasterError) as e:
            raise _fail(str(e)) from e
    typer.echo(json.dumps(report))
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_cli_looks.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 7: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`330 passed, 10 skipped`)

- [ ] **Step 8: Commit**

```bash
git add editz/cli.py tests/test_cli_looks.py
git commit -m "feat: editz bake-lut, looks, grade-preview and grade"
```

---

### Task 8: Platform selection and safe-zone intersection

**Files:**
- Create: `editz/platforms.py`
- Test: `tests/test_platforms.py`

- [ ] **Step 1: Decisions**

- `select_platforms(cfg, platforms=, platform=)`: `--platform x` → `[x]` (just that zone), `--platforms a,b` → those, neither → reels, shorts, tiktok. Unknown names fail listing the configured ones.
- `intersect` takes the largest margin per side; `safe_rect` turns fractions into pixels (`x0 = round(left·W)`, `x1 = W − round(right·W)`). At 1080×1920 the default intersection is x 65–918, y 269–1498 (853×1229). Plan 2d's caption placement and QA reuse `SafeRect.contains`.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_platforms.py`:

```python
import pytest

from editz.config import Config, PlatformConfig, SafeZone
from editz.platforms import PlatformError, intersect, safe_rect, safe_zone_for, select_platforms


def test_select_platforms():
    cfg = Config()
    assert select_platforms(cfg) == ["reels", "shorts", "tiktok"]
    assert select_platforms(cfg, platforms="tiktok, reels,tiktok") == ["tiktok", "reels"]
    assert select_platforms(cfg, platform="shorts") == ["shorts"]
    with pytest.raises(PlatformError, match="unknown platform.*snapchat.*configured: reels, shorts, tiktok"):
        select_platforms(cfg, platforms="snapchat")
    with pytest.raises(PlatformError, match="not both"):
        select_platforms(cfg, platforms="reels", platform="reels")


def test_default_intersection_matches_spec():
    """Spec: avoid roughly the top 14%, bottom 22% and right 15%."""
    zone = safe_zone_for(Config(), ["reels", "shorts", "tiktok"])
    assert zone == SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15)
    rect = safe_rect(zone, 1080, 1920)
    assert (rect.x0, rect.y0, rect.x1, rect.y1) == (65, 269, 918, 1498)
    assert (rect.width, rect.height) == (853, 1229)
    assert rect.contains(65, 269, 918, 1498) and not rect.contains(60, 300, 900, 1400)


def test_single_platform_zone_and_custom():
    cfg = Config(platforms={"square": PlatformConfig(safe_zone=SafeZone(top=0, bottom=0, left=0, right=0))})
    assert "reels" in cfg.platforms  # defaults survive a custom platform
    assert safe_zone_for(cfg, ["reels"]).top == 0.12
    assert intersect([cfg.platforms["square"].safe_zone]).right == 0
    with pytest.raises(PlatformError):
        intersect([])
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_platforms.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.platforms'`

- [ ] **Step 4: Implement `editz/platforms.py`**

Create `editz/platforms.py`:

```python
"""Target platforms and their safe zones ([platforms.<name>.safe_zone] in config.toml).

By default text must fit every selected platform at once, so the usable area is the intersection of their
safe areas: the largest margin on each side. `--platform <name>` uses just that platform's zone.
"""
from dataclasses import dataclass

from editz.config import Config, SafeZone

DEFAULT_TARGETS = ("reels", "shorts", "tiktok")


class PlatformError(Exception):
    pass


def select_platforms(cfg: Config, platforms: str | None = None, platform: str | None = None) -> list[str]:
    """`--platform x` -> [x]; `--platforms a,b` -> [a, b]; neither -> reels, shorts, tiktok (those configured)."""
    if platform and platforms:
        raise PlatformError("give --platform or --platforms, not both")
    names = [platform] if platform else ([n.strip() for n in platforms.split(",") if n.strip()] if platforms
                                         else [n for n in DEFAULT_TARGETS if n in cfg.platforms])
    unknown = [n for n in names if n not in cfg.platforms]
    if unknown or not names:
        raise PlatformError(f"unknown platform(s) {', '.join(unknown) or '(none given)'}; "
                            f"configured: {', '.join(sorted(cfg.platforms))}")
    return list(dict.fromkeys(names))


def intersect(zones: list[SafeZone]) -> SafeZone:
    if not zones:
        raise PlatformError("no safe zones to intersect")
    return SafeZone(**{side: max(getattr(z, side) for z in zones) for side in ("top", "bottom", "left", "right")})


@dataclass(frozen=True)
class SafeRect:
    """The usable area in pixels: x0 <= x < x1, y0 <= y < y1."""

    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    def contains(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        return self.x0 <= x0 and self.y0 <= y0 and x1 <= self.x1 and y1 <= self.y1


def safe_rect(zone: SafeZone, width: int, height: int) -> SafeRect:
    return SafeRect(round(zone.left * width), round(zone.top * height),
                    width - round(zone.right * width), height - round(zone.bottom * height))


def safe_zone_for(cfg: Config, names: list[str]) -> SafeZone:
    return intersect([cfg.platforms[n].safe_zone for n in names])
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_platforms.py -q`
Expected: PASS (`3 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/platforms.py tests/test_platforms.py
git commit -m "feat: platform selection and safe-zone intersection"
```

---

### Task 9: Contrast-picked text colour

**Files:**
- Create: `editz/contrast.py`
- Test: `tests/test_contrast.py`

- [ ] **Step 1: Decisions**

- WCAG 2.x relative luminance (sRGB linearised, 0.2126/0.7152/0.0722) and ratio `(L1 + 0.05)/(L2 + 0.05)`; the default minimum is 4.5 (`[text] min_contrast`).
- Video text sits on busy frames, so each candidate is judged against its **worst** background: white (#FFFFFF) against the 90th-percentile luminance of the region, near-black (#101010) against the 10th. The better of the two wins; the outline/shadow/box colour is the other one.
- Below the minimum, `auto` adds a box in the opposite colour at 75% opacity (ASS alpha 0x40) and the ratio is recomputed against that box blended over the worst background. A forced style is reported honestly (`contrast_ok: false` if it falls short).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_contrast.py`:

```python
import numpy as np
import pytest

from editz.contrast import contrast_ratio, hex_colour, luminance, pick


def _field(rgb, h=10, w=10):
    return np.tile(np.array(rgb, dtype=float), (h, w, 1))


def test_luminance_and_ratio_match_wcag():
    assert luminance(np.array([1.0, 1.0, 1.0])) == pytest.approx(1.0)
    assert luminance(np.array([0.0, 0.0, 0.0])) == 0.0
    assert luminance(np.array([0.5, 0.5, 0.5])) == pytest.approx(0.2140, abs=1e-4)
    assert contrast_ratio(1.0, 0.0) == pytest.approx(21.0)
    assert contrast_ratio(0.0, 1.0) == pytest.approx(21.0)
    # #777777 on white is the classic 4.48:1
    assert contrast_ratio(1.0, float(luminance(np.array([0x77 / 255] * 3)))) == pytest.approx(4.48, abs=0.01)
    assert hex_colour((1.0, 0.0627, 0.5)) == "#FF1080"


def test_dark_background_gets_white_text():
    p = pick(_field([0.1, 0.1, 0.15]))
    assert (p.text, p.outline, p.box) == ("#FFFFFF", "#101010", False)
    assert p.contrast_ratio > 15


def test_bright_background_gets_dark_text():
    p = pick(_field([0.95, 0.92, 0.85]))
    assert (p.text, p.outline, p.box) == ("#101010", "#FFFFFF", False)
    assert p.contrast_ratio > 12


def test_mid_grey_busy_background_gets_a_box():
    rng = np.random.default_rng(3)
    busy = rng.uniform(0.2, 0.8, size=(40, 40, 1)).repeat(3, axis=2)
    p = pick(busy, min_ratio=4.5)
    assert p.box is True and p.contrast_ratio >= 4.5
    plain = pick(busy, box=False)
    assert plain.box is False and plain.contrast_ratio < 4.5


def test_worst_case_not_mean():
    """Half black, half white: the mean says 'mid grey', but each colour must survive its worst half."""
    half = np.concatenate([_field([0, 0, 0], 5), _field([1, 1, 1], 5)])
    p = pick(half)
    assert p.background_luminance == pytest.approx(0.5)
    assert p.box is True


def test_as_dict_rounds():
    d = pick(_field([0.1, 0.1, 0.1])).as_dict()
    assert set(d) == {"text", "outline", "background_luminance", "worst_luminance", "contrast_ratio", "box"}
    assert d["contrast_ratio"] == round(d["contrast_ratio"], 3)
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_contrast.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.contrast'`

- [ ] **Step 4: Implement `editz/contrast.py`**

Create `editz/contrast.py`:

```python
"""Pick a legible text colour from the pixels behind the text (WCAG 2.x relative luminance and contrast ratio).

The ratio is (L_light + 0.05) / (L_dark + 0.05), 1..21; WCAG asks 4.5 for body text. Video text sits on busy
backgrounds, so each candidate colour is judged against the worst part of its background: white text against
the 90th-percentile (brightest) luminance, dark text against the 10th-percentile (darkest). If neither reaches
the minimum, the text gets a semi-opaque box in the opposite colour and the ratio is recomputed against the box
blended over the background.
"""
from dataclasses import asdict, dataclass

import numpy as np

LIGHT = (1.0, 1.0, 1.0)
DARK = (0.0627, 0.0627, 0.0627)  # #101010
BOX_OPACITY = 0.75


def linear(rgb: np.ndarray) -> np.ndarray:
    """sRGB 0..1 -> linear light."""
    rgb = np.asarray(rgb, dtype=np.float64)
    return np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)


def luminance(rgb: np.ndarray) -> np.ndarray:
    """WCAG relative luminance of sRGB 0..1 values (last axis = r, g, b)."""
    lin = linear(rgb)
    return lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722


def contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def hex_colour(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(c * 255):02X}" for c in rgb)


@dataclass(frozen=True)
class ContrastPick:
    text: str  # "#RRGGBB"
    outline: str  # the opposite colour, for outline / shadow / box
    background_luminance: float  # mean luminance behind the text
    worst_luminance: float  # the percentile the chosen colour was judged against
    contrast_ratio: float  # text vs worst background (vs the box when boxed)
    box: bool  # True when a box was needed (or forced) to reach the minimum

    def as_dict(self) -> dict:
        return {k: round(v, 3) if isinstance(v, float) else v for k, v in asdict(self).items()}


def pick(region: np.ndarray, min_ratio: float = 4.5, box: bool | None = None) -> ContrastPick:
    """Choose light or dark text for the (h, w, 3) sRGB 0..1 pixels behind it.

    box=None: add a box only if needed; True/False forces it on/off (the ratio is still reported honestly).
    """
    lum = luminance(region.reshape(-1, 3))
    mean, lo, hi = float(lum.mean()), float(np.percentile(lum, 10)), float(np.percentile(lum, 90))
    l_light, l_dark = float(luminance(np.array(LIGHT))), float(luminance(np.array(DARK)))
    light_ratio, dark_ratio = contrast_ratio(l_light, hi), contrast_ratio(l_dark, lo)
    use_light = light_ratio >= dark_ratio
    text, other = (LIGHT, DARK) if use_light else (DARK, LIGHT)
    worst = hi if use_light else lo
    ratio = light_ratio if use_light else dark_ratio
    boxed = ratio < min_ratio if box is None else box
    if boxed:  # the box (opposite colour at BOX_OPACITY) blended over the worst background
        l_other = float(luminance(np.array(other)))
        lin_worst = BOX_OPACITY * l_other + (1 - BOX_OPACITY) * worst
        ratio = contrast_ratio(float(luminance(np.array(text))), lin_worst)
    return ContrastPick(hex_colour(text), hex_colour(other), mean, worst, ratio, boxed)
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_contrast.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/contrast.py tests/test_contrast.py
git commit -m "feat: WCAG-style contrast picker for text colour and box"
```

---

### Task 10: Font catalog, font validation, variable-font instances, `fonts add`

**Files:**
- Create: `editz/fonts.py`
- Create: `tests/fontfix.py`
- Test: `tests/test_fonts.py`

- [ ] **Step 1: Decisions**

- `fonts/fonts.json` = `FontCatalog{version, google_fonts_commit, families[]}`; a `FontFamily` has `id` (slug), `family`, `category`, `tags` (the spec's moods: bold, energetic, elegant, calm, playful, adventurous, minimal), `roles` (display, body), `license` (`OFL-1.1`, `Apache-2.0` or `user-supplied`), `copyright`, `license_file`, `source` (`google-fonts` | `user`) and `files[]`. Catalog paths are relative POSIX paths that must resolve inside `fonts/` (no `..`, no symlink escape).
- **How libass finds a font.** ASS styles name a font by family + Bold flag, matched GDI-style against the legacy family name (name ID 1) and subfamily. Poppins' static files show the convention: `Poppins-Bold.ttf` is family "Poppins" subfamily "Bold", but `Poppins-Black.ttf` is family **"Poppins Black"** subfamily "Regular". So each `FontFile` records the exact `ass_name` (name ID 1) and `ass_bold` (subfamily Bold/Bold Italic) that select it, and the ASS writer uses those.
- **Variable fonts are instantiated.** Seven of the 18 curated families exist in google/fonts only as variable fonts, and two of them default to a thin instance: `Montserrat[wght].ttf` has default wght 100 and its name ID 1 is "Montserrat Thin"; `SpaceGrotesk[wght].ttf` defaults to Light. libass would render those defaults. `instantiate()` pins `wght` (other axes, e.g. Inter's `opsz`, at their defaults) with `fontTools.varLib.instancer` and renames the result the static way: 400 → "<Family>" Regular, 700 → "<Family>" Bold, others → "<Family> <WeightName>" Regular (fontTools' own `updateFontNames` fails on Inter: its STAT has no axis value for a pinned `opsz`). Fonts are opened with `recalcTimestamp=False`, so instances are byte-identical run to run.
- `fonts add <file>`: `.ttf`/`.otf` only; validated by parsing with fontTools (`name`, `cmap`, `OS/2`, `head` required; WOFF/WOFF2/TTC refused; variable fonts refused with a hint). The file is copied to `fonts/user/<id>/<sanitised name>` unless it already lives inside `fonts/` (the spec's "dropped into fonts/"), in which case it is recorded in place. Licence `user-supplied`; copyright from name ID 0. Adding more files to the same family merges files, tags and roles.
- Test fonts come from `tests/fontfix.py`: a fontTools `FontBuilder` font where every glyph is a solid 500×700-unit block on a 600-unit advance (upem 1000, win ascent+descent 1200), optionally with a `wght` axis whose 900 master widens glyphs. Solid blocks make libass's output easy to check in Task 13.

- [ ] **Step 2: Create the test font builder**

Create `tests/fontfix.py`:

```python
"""Tiny but valid TrueType fonts built with fontTools, so font tests need no downloads.

Every glyph is a rectangle `advance` units wide; a variable font gets a wght axis whose bold master widens
the glyphs, so instancing is observable.
"""
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib.tables.TupleVariation import TupleVariation

CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 !?.,'"


def _box(width: int):
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((width - 50, 700))
    pen.lineTo((width - 50, 0))
    pen.closePath()
    return pen.glyph()


def make_font(path: Path, family: str = "Test Sans", style: str = "Regular", weight: int = 400,
              advance: int = 600, variable: bool = False) -> Path:
    names = [".notdef"] + [f"g{ord(c)}" for c in CHARS]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord(c): f"g{ord(c)}" for c in CHARS})
    glyphs = {n: _box(advance) for n in names}
    glyphs["g32"] = TTGlyphPen(None).glyph()  # space: no outline
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (advance, 0 if n == "g32" else 50) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    ps = family.replace(" ", "") + "-" + style.replace(" ", "")
    fb.setupNameTable({"familyName": family, "styleName": style, "uniqueFontIdentifier": ps,
                       "fullName": f"{family} {style}", "psName": ps, "version": "Version 1.000",
                       "copyright": f"Copyright 2026 The {family} Project Authors"})
    fb.setupOS2(usWeightClass=weight, sTypoAscender=800, sTypoDescender=-200, usWinAscent=900, usWinDescent=300,
                fsSelection=0x20 if style == "Bold" else 0x40)
    fb.setupPost()
    fb.setupHead(unitsPerEm=1000, created=3786912000, modified=3786912000)  # 2024, in seconds since 1904
    if variable:
        fb.setupFvar(axes=[("wght", 100, 400, 900, "Weight")],
                     instances=[{"location": {"wght": 400}, "stylename": "Regular"},
                                {"location": {"wght": 700}, "stylename": "Bold"}])
        def deltas(name):
            # at wght 900 the box's right edge moves +100 units and the advance +160 (4 phantom points last)
            outline = [] if name == "g32" else [(30, 0), (30, 0), (130, 0), (130, 0)]
            return [TupleVariation({"wght": (0, 1.0, 1.0)}, outline + [(0, 0), (160, 0), (0, 0), (0, 0)])]

        fb.setupGvar({n: deltas(n) for n in names})
    fb.save(str(path))
    return path
```

- [ ] **Step 3: Write the failing tests**

Create `tests/test_fonts.py`:

```python
import json
import os
from pathlib import Path

import pytest
from fontfix import make_font

from editz.fonts import (
    FontError, add_font, find_family, font_info, font_path, instantiate, load_catalog, pick_file, sha256_bytes,
)


def test_font_info(tmp_path: Path):
    info = font_info(make_font(tmp_path / "b.ttf", family="Test Sans", style="Bold", weight=700).read_bytes())
    assert (info["family"], info["legacy_family"], info["weight"], info["bold"], info["variable"]) == (
        "Test Sans", "Test Sans", 700, True, False)
    with pytest.raises(FontError, match="not a TrueType"):
        font_info(b"definitely not a font" * 10)
    with pytest.raises(FontError, match="WOFF"):
        font_info(b"wOF2" + bytes(100))


def test_instantiate_static_naming_and_determinism(tmp_path: Path):
    var = make_font(tmp_path / "v.ttf", family="Test Sans", variable=True).read_bytes()
    bold = instantiate(var, "Test Sans", 700)
    assert bold == instantiate(var, "Test Sans", 700)  # deterministic bytes
    info = font_info(bold)
    assert (info["legacy_family"], info["subfamily"], info["weight"], info["bold"], info["variable"]) == (
        "Test Sans", "Bold", 700, True, False)
    black = font_info(instantiate(var, "Test Sans", 900))
    assert (black["legacy_family"], black["family"], black["subfamily"], black["bold"]) == (
        "Test Sans Black", "Test Sans", "Regular", False)
    with pytest.raises(FontError, match="outside"):
        instantiate(var, "Test Sans", 950)
    with pytest.raises(FontError, match="not a variable"):
        instantiate(make_font(tmp_path / "s.ttf").read_bytes(), "x", 400)


def test_add_user_font(tmp_path: Path):
    root = tmp_path / "fonts"
    mine = make_font(tmp_path / "My Brand Font.ttf", family="My Brand", style="Bold", weight=700)
    fam = add_font(root, mine, ["bold", "energetic"], ["display"])
    assert (fam.id, fam.license, fam.source, fam.tags, fam.roles) == (
        "my-brand", "user-supplied", "user", ["bold", "energetic"], ["display"])
    assert fam.files[0].path == "user/my-brand/My_Brand_Font.ttf" and fam.files[0].ass_bold
    assert sha256_bytes((root / fam.files[0].path).read_bytes()) == fam.files[0].sha256
    regular = make_font(root / "dropped.ttf", family="My Brand")  # already inside fonts/: recorded in place
    fam = add_font(root, regular, ["calm"], ["body"])
    assert [f.path for f in fam.files] == ["dropped.ttf", "user/my-brand/My_Brand_Font.ttf"]
    assert fam.tags == ["bold", "calm", "energetic"] and fam.roles == ["body", "display"]
    assert [f.id for f in load_catalog(root).families] == ["my-brand"]


def test_add_font_rejections(tmp_path: Path):
    root = tmp_path / "fonts"
    (tmp_path / "x.woff").write_bytes(b"wOFF")
    with pytest.raises(FontError, match="only .ttf and .otf"):
        add_font(root, tmp_path / "x.woff", [], [])
    (tmp_path / "fake.ttf").write_text("hello")
    with pytest.raises(FontError, match="not a TrueType"):
        add_font(root, tmp_path / "fake.ttf", [], [])
    with pytest.raises(FontError, match="variable"):
        add_font(root, make_font(tmp_path / "v.ttf", variable=True), [], [])
    with pytest.raises(FontError, match="--tags/--role: 'spooky'"):
        add_font(root, make_font(tmp_path / "o.ttf", family="Other"), ["spooky"], [])
    with pytest.raises(FontError, match="--tags/--role: 'title'"):
        add_font(root, make_font(tmp_path / "p.ttf", family="Other"), [], ["title"])


def test_catalog_paths_cannot_escape(tmp_path: Path):
    root = tmp_path / "fonts"
    root.mkdir()
    fam = {"id": "x", "family": "X", "license": "user-supplied", "source": "user",
           "files": [{"path": "../outside.ttf", "weight": 400, "ass_name": "X", "ass_bold": False, "sha256": "0"}]}
    (root / "fonts.json").write_text(json.dumps({"version": 1, "families": [fam]}))
    with pytest.raises(FontError, match="relative"):
        load_catalog(root)
    os.symlink(tmp_path, root / "link")
    with pytest.raises(FontError, match="outside"):
        font_path(root, "link/x.ttf")


def test_find_and_pick(tmp_path: Path):
    root = tmp_path / "fonts"
    for style, weight in (("Regular", 400), ("Bold", 700)):
        add_font(root, make_font(tmp_path / f"{style}.ttf", family="Test Sans", style=style, weight=weight), [], [])
    add_font(root, make_font(tmp_path / "black.ttf", family="Test Sans Black", weight=900), [], [], family="Test Sans")
    cat = load_catalog(root)
    sans = find_family(cat, "test sans")
    assert [f.weight for f in sans.files] == [400, 700, 900]
    assert pick_file(sans, 700).ass_name == "Test Sans" and pick_file(sans, 700).ass_bold
    assert pick_file(sans, 800).ass_name == "Test Sans Black"  # ties go to the heavier weight
    assert find_family(cat, "TEST-SANS") is sans
    with pytest.raises(FontError, match="no font family 'Comic'.*known: Test Sans"):
        find_family(cat, "Comic")
```

- [ ] **Step 4: Run it to verify it fails**

Run: `uv run pytest tests/test_fonts.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.fonts'`

- [ ] **Step 5: Implement `editz/fonts.py`**

Create `editz/fonts.py`:

```python
"""The font library: fonts/fonts.json plus the curated Google Fonts set and your own fonts.

`editz fonts sync` downloads the curated families from the google/fonts GitHub repo at a pinned commit and
checks every font file against a pinned sha256. Several families ship only as variable fonts (Oswald,
Montserrat, Inter, Space Grotesk, Syne, Playfair Display, Caveat) whose default instance can be Thin or Light;
libass picks fonts by family name + bold flag and doesn't select variable instances, so sync instantiates the
weights editz uses as static TTFs (fontTools.varLib.instancer) and names them the way static families are named
(400 = "<Family>" Regular, 700 = "<Family>" Bold, others = "<Family> <Weight>" Regular). The catalog records,
per file, the exact ASS Fontname + Bold flag that select it.

These files are only used locally to render video; nothing modified is redistributed, so the OFL's Reserved
Font Name rule (Playfair Display, Abril Fatface, Lobster, Righteous, DM Serif Display's "Source") is not
triggered. Permanent Marker is Apache-2.0, not OFL, and is recorded as such.
"""
import hashlib
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from fontTools.ttLib import TTFont, TTLibError
from fontTools.varLib import instancer
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from editz.fsutil import read_json, write_json
from editz.looks import slugify

Mood = Literal["bold", "energetic", "elegant", "calm", "playful", "adventurous", "minimal"]
Role = Literal["display", "body"]
License = Literal["OFL-1.1", "Apache-2.0", "user-supplied"]
WEIGHT_NAMES = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium", 600: "SemiBold",
                700: "Bold", 800: "ExtraBold", 900: "Black"}
FONT_EXTS = (".ttf", ".otf")


class FontError(Exception):
    pass


def _relpath(p: str) -> str:
    pp = PurePosixPath(p)
    if pp.is_absolute() or ".." in pp.parts or not pp.parts:
        raise ValueError(f"font paths must be relative to the fonts folder: {p!r}")
    return p


RelPath = Annotated[str, AfterValidator(_relpath)]


class FontFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: RelPath  # relative to the fonts folder (POSIX)
    weight: int = Field(ge=1, le=1000)
    italic: bool = False
    ass_name: str  # ASS Style Fontname that selects this file (its legacy family name, name ID 1)
    ass_bold: bool  # ASS Bold flag that selects it (its subfamily is Bold / Bold Italic)
    sha256: str
    origin: str | None = None  # "<repo path>@<sha256>" for synced files
    instance: dict[str, float] | None = None  # axis location when instantiated from a variable font


class FontFamily(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    family: str
    category: str | None = None
    tags: list[Mood] = []
    roles: list[Role] = []
    license: License
    copyright: str = ""
    license_file: str | None = None  # relative path of the licence text
    source: Literal["google-fonts", "user"]
    files: list[FontFile]


class FontCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    google_fonts_commit: str | None = None
    families: list[FontFamily] = []


def catalog_path(root: Path) -> Path:
    return root / "fonts.json"


def font_path(root: Path, rel: str) -> Path:
    """A catalog path -> absolute path, refusing anything that escapes the fonts folder."""
    try:
        _relpath(rel)
    except ValueError as e:
        raise FontError(str(e)) from e
    base = root.resolve()
    p = (base / rel).resolve()
    if base not in p.parents:
        raise FontError(f"{rel!r} resolves outside {base}")
    return p


def load_catalog(root: Path) -> FontCatalog:
    path = catalog_path(root)
    if not path.exists():
        return FontCatalog()
    try:
        catalog = FontCatalog.model_validate(read_json(path))
    except ValidationError as e:
        err = e.errors()[0]
        raise FontError(f"invalid {path}: {'.'.join(str(x) for x in err['loc'])}: {err['msg']}") from e
    except (OSError, ValueError) as e:
        raise FontError(f"cannot read {path}: {e}") from e
    for fam in catalog.families:
        for f in fam.files:
            font_path(root, f.path)
    return catalog


def save_catalog(root: Path, catalog: FontCatalog) -> None:
    write_json(catalog_path(root), catalog.model_dump(mode="json"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _open(data: bytes) -> TTFont:
    try:
        return TTFont(io.BytesIO(data), recalcTimestamp=False, lazy=False)
    except (TTLibError, AssertionError, OSError, ValueError, KeyError, IndexError) as e:
        raise FontError(f"not a TrueType/OpenType font: {e}") from e


def font_info(data: bytes) -> dict:
    """What editz needs to know about a font file. Raises FontError for anything that isn't a usable TTF/OTF."""
    if data[:4] in (b"wOFF", b"wOF2", b"ttcf"):
        raise FontError("WOFF/WOFF2 and font collections (.ttc) are not supported; use a .ttf or .otf")
    font = _open(data)
    for table in ("name", "cmap", "OS/2", "head"):
        if table not in font:
            raise FontError(f"font has no {table!r} table")
    names = font["name"]
    family = names.getDebugName(1)
    if not family:
        raise FontError("font has no family name (name ID 1)")
    sub = names.getDebugName(2) or "Regular"
    os2 = font["OS/2"]
    return {
        "family": names.getDebugName(16) or family,
        "legacy_family": family,
        "subfamily": sub,
        "weight": int(os2.usWeightClass),
        "italic": bool(os2.fsSelection & 1) or "italic" in sub.lower(),
        "bold": sub.lower() in ("bold", "bold italic"),
        "variable": "fvar" in font,
        "axes": {a.axisTag: (a.minValue, a.defaultValue, a.maxValue) for a in font["fvar"].axes} if "fvar" in font else {},
        "copyright": names.getDebugName(0) or "",
    }


def _set_names(font: TTFont, family: str, weight: int) -> None:
    """Static-family naming for an instance: 400/700 are the RIBBI Regular/Bold of `family`, others get their
    own legacy family '<family> <WeightName>' (as Poppins' static files do)."""
    wname = WEIGHT_NAMES.get(weight, str(weight))
    ribbi = weight in (400, 700)
    legacy = family if ribbi else f"{family} {wname}"
    sub = ("Bold" if weight == 700 else "Regular") if ribbi else "Regular"
    ps = f"{family.replace(' ', '')}-{wname}"
    name = font["name"]
    for nid in (16, 17, 21, 22, 25):
        name.removeNames(nameID=nid)
    for nid, value in ((1, legacy), (2, sub), (3, f"{ps};editz-instance"), (4, f"{family} {wname}"), (6, ps)):
        name.setName(value, nid, 3, 1, 0x409)
        name.setName(value, nid, 1, 0, 0)
    if not ribbi:
        name.setName(family, 16, 3, 1, 0x409)
        name.setName(wname, 17, 3, 1, 0x409)
    os2 = font["OS/2"]
    os2.usWeightClass = weight
    os2.fsSelection = (os2.fsSelection & ~0b1100001) | (0x20 if weight == 700 else 0x40)
    font["head"].macStyle = (font["head"].macStyle & ~1) | (1 if weight == 700 else 0)


def instantiate(data: bytes, family: str, weight: int) -> bytes:
    """A static instance of a variable font at `weight` (other axes at their defaults), deterministically."""
    font = _open(data)
    if "fvar" not in font:
        raise FontError(f"{family}: not a variable font")
    axes = {a.axisTag: a for a in font["fvar"].axes}
    if "wght" not in axes or not axes["wght"].minValue <= weight <= axes["wght"].maxValue:
        raise FontError(f"{family}: weight {weight} is outside the font's wght axis")
    location = {tag: (weight if tag == "wght" else a.defaultValue) for tag, a in axes.items()}
    static = instancer.instantiateVariableFont(font, location)
    _set_names(static, family, weight)
    out = io.BytesIO()
    static.save(out)
    return out.getvalue()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, 0o644)


def _safe_filename(name: str) -> str:
    stem, ext = os.path.splitext(name)
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem).lstrip(".")[:100] or "font"
    return stem + ext.lower()


def add_font(root: Path, file: Path, tags: list[str], roles: list[str], family: str | None = None) -> FontFamily:
    """Add a user font (copied into fonts/user/<id>/ unless it is already inside the fonts folder)."""
    if file.suffix.lower() not in FONT_EXTS:
        raise FontError(f"{file}: only .ttf and .otf fonts can be added")
    try:
        data = file.read_bytes()
    except OSError as e:
        raise FontError(f"cannot read {file}: {e}") from e
    info = font_info(data)
    if info["variable"]:
        raise FontError(f"{file.name} is a variable font; add static weights (libass can't pick variable "
                        "instances), or instance it first")
    fam_name = family or info["family"]
    fam_id = slugify(fam_name)
    if not fam_id:
        raise FontError(f"cannot derive a family id from {fam_name!r}; pass --family")
    try:
        moods = FontFamily.model_validate({"id": fam_id, "family": fam_name, "license": "user-supplied",
                                           "source": "user", "files": [], "tags": tags, "roles": roles})
    except ValidationError as e:
        err = e.errors()[0]
        raise FontError(f"invalid --tags/--role: {err['input']!r}: {err['msg']}") from e
    root.mkdir(parents=True, exist_ok=True)
    base = root.resolve()
    src = file.resolve()
    if base in src.parents:
        rel = src.relative_to(base).as_posix()
    else:
        rel = f"user/{fam_id}/{_safe_filename(file.name)}"
        _write(base / rel, data)
    catalog = load_catalog(root)
    existing = next((f for f in catalog.families if f.id == fam_id), None)
    if existing is not None and existing.source != "user":
        raise FontError(f"{fam_name!r} is a synced Google Fonts family; pass --family to add it under another name")
    entry = FontFile(path=rel, weight=info["weight"], italic=info["italic"], ass_name=info["legacy_family"],
                     ass_bold=info["bold"], sha256=sha256_bytes(data))
    files = [f for f in (existing.files if existing else []) if f.path != rel] + [entry]
    fam = moods.model_copy(update={
        "files": sorted(files, key=lambda f: (f.italic, f.weight)),
        "tags": sorted(set(moods.tags) | set(existing.tags if existing else [])),
        "roles": sorted(set(moods.roles) | set(existing.roles if existing else [])),
        "copyright": info["copyright"],
    })
    catalog.families = [f for f in catalog.families if f.id != fam_id] + [fam]
    save_catalog(root, catalog)
    return fam


def find_family(catalog: FontCatalog, name: str) -> FontFamily:
    key = name.strip().lower()
    for fam in catalog.families:
        if key in (fam.id, fam.family.lower()):
            return fam
    known = ", ".join(sorted(f.family for f in catalog.families)) or "none (run `editz fonts sync`)"
    raise FontError(f"no font family {name!r} in the catalog (known: {known})")


def pick_file(fam: FontFamily, weight: int = 400, italic: bool = False) -> FontFile:
    """The file closest to the wanted weight (upright unless italic is asked for and exists)."""
    pool = [f for f in fam.files if f.italic == italic] or fam.files
    if not pool:
        raise FontError(f"{fam.family} has no font files")
    return min(pool, key=lambda f: (abs(f.weight - weight), -f.weight))
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_fonts.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 7: Commit**

```bash
git add editz/fonts.py tests/fontfix.py tests/test_fonts.py
git commit -m "feat: font catalog, validation, static instances of variable fonts, fonts add"
```

---

### Task 11: The curated Google Fonts set and `sync_fonts`

**Files:**
- Modify: `editz/fonts.py` (imports; curated set + sync appended)
- Test: `tests/test_fonts_sync.py`

- [ ] **Step 1: Facts and decisions (checked against GitHub on 2026-10-18)**

- Pinned commit: **google/fonts `47d54ca1ebb14fd864695f1d39dc734f39017c33`** (main, committed 2026-10-16). Files come from `https://raw.githubusercontent.com/google/fonts/<sha>/<folder>/<file>` and every font file is checked against the sha256 below before anything is installed; a mismatch aborts that family and leaves the previous install untouched.
- Folder listing at that commit (via the GitHub contents API):

| family | folder | files used | kind |
| --- | --- | --- | --- |
| Bebas Neue | ofl/bebasneue | BebasNeue-Regular.ttf | static |
| Anton | ofl/anton | Anton-Regular.ttf | static |
| Archivo Black | ofl/archivoblack | ArchivoBlack-Regular.ttf | static |
| Oswald | ofl/oswald | Oswald[wght].ttf (wght 200–700, default 400) | variable → 400, 500, 600, 700 |
| Bungee | ofl/bungee | Bungee-Regular.ttf | static |
| Montserrat | ofl/montserrat | Montserrat[wght].ttf (100–900, **default 100**) | variable → 400–900 |
| Poppins | ofl/poppins | Poppins-{Regular,Medium,SemiBold,Bold,ExtraBold,Black}.ttf | static (18 files; thin/light/italics skipped) |
| Inter | ofl/inter | Inter[opsz,wght].ttf (opsz 14–32, wght 100–900) | variable → 400–900 |
| Space Grotesk | ofl/spacegrotesk | SpaceGrotesk[wght].ttf (300–700, **default 300**) | variable → 400, 500, 700 |
| Syne | ofl/syne | Syne[wght].ttf (400–800) | variable → 400, 600, 700, 800 |
| Playfair Display | ofl/playfairdisplay | PlayfairDisplay[wght].ttf (400–900) | variable → 400, 700, 900 |
| DM Serif Display | ofl/dmserifdisplay | DMSerifDisplay-Regular.ttf | static |
| Abril Fatface | ofl/abrilfatface | AbrilFatface-Regular.ttf | static |
| Caveat | ofl/caveat | Caveat[wght].ttf (400–700) | variable → 400, 700 |
| Permanent Marker | **apache**/permanentmarker | PermanentMarker-Regular.ttf | static, **Apache-2.0** |
| Pacifico | ofl/pacifico | Pacifico-Regular.ttf | static |
| Lobster | ofl/lobster | Lobster-Regular.ttf | static |
| Righteous | ofl/righteous | Righteous-Regular.ttf | static |

  Italic variable files exist for Montserrat, Inter and Playfair Display; they are not synced (no caption style uses italics yet).
- **Licences.** 17 families are OFL-1.1 (`OFL.txt`); Permanent Marker is Apache-2.0 (`LICENSE.txt`) — both allow commercial use. Five declare Reserved Font Names (Abril Fatface, Lobster, Playfair Display, Righteous, DM Serif Display's "Source"). Instancing is a modification, but the RFN rule only restricts *distributing* modified fonts; editz only uses them locally to render pixels, and `fonts/` is gitignored.
- `copyright` comes from `METADATA.pb` (`fonts { copyright: "…" }`), `category` from its `category:`; the licence text is saved next to the fonts as `fonts/google/<id>/OFL.txt` (or `LICENSE.txt`).
- Install is staged per family (`fonts/.staging-<id>/` → `fonts/google/<id>/`, the old folder moved aside and removed only after the swap), and the catalog is saved after each family, so an interrupted sync keeps what it finished. A family already installed with the pinned origins and matching file hashes is skipped without any network access; a corrupted file triggers a reinstall. User families are always kept.
- Network is only touched in `sync_fonts` via the injectable `get(url) -> bytes` (`http_get` uses urllib with a 60 s timeout). The real sync was run once while writing this plan: 18 families, 8.6 MB on disk, ~60 s including instancing; the opt-in test below repeats it.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_fonts_sync.py`:

```python
"""`editz fonts sync` against a fake google/fonts (mocked HTTP), plus an opt-in real download."""
import os
from pathlib import Path

import pytest
from fontfix import make_font

from editz.fonts import (
    CURATED, GOOGLE_FONTS_COMMIT, Curated, CuratedFile, FontError, add_font, find_family, font_path, load_catalog,
    parse_metadata, sha256_bytes, sync_fonts,
)

METADATA = 'name: "Test Sans"\ndesigner: "Someone"\nlicense: "OFL"\ncategory: "SANS_SERIF"\n' \
           'fonts {\n  name: "Test Sans"\n  copyright: "Copyright 2026 The \\"Test\\" Authors"\n}\n'


@pytest.fixture
def repo(tmp_path: Path):
    """A fake google/fonts folder: a static family and a variable one, plus a getter that records calls."""
    src = tmp_path / "gf"
    src.mkdir()
    static = make_font(src / "TestDisplay-Regular.ttf", family="Test Display").read_bytes()
    var = make_font(src / "TestSans[wght].ttf", family="Test Sans", variable=True).read_bytes()
    files = {"ofl/testdisplay/TestDisplay-Regular.ttf": static, "ofl/testsans/TestSans[wght].ttf": var,
             "ofl/testdisplay/METADATA.pb": METADATA.encode(), "ofl/testsans/METADATA.pb": METADATA.encode(),
             "ofl/testdisplay/OFL.txt": b"SIL OPEN FONT LICENSE", "ofl/testsans/OFL.txt": b"SIL OPEN FONT LICENSE"}
    curated = (
        Curated("test-display", "Test Display", "ofl/testdisplay",
                (CuratedFile("TestDisplay-Regular.ttf", sha256_bytes(static)),), ("bold",), ("display",)),
        Curated("test-sans", "Test Sans", "ofl/testsans",
                (CuratedFile("TestSans[wght].ttf", sha256_bytes(var), (400, 700, 900)),), ("minimal",), ("body",)),
    )
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        prefix = f"https://raw.githubusercontent.com/google/fonts/{GOOGLE_FONTS_COMMIT}/"
        assert url.startswith(prefix)
        return files[url.removeprefix(prefix)]

    return curated, get, calls, files


def test_curated_set_matches_spec():
    assert [c.family for c in CURATED] == [
        "Bebas Neue", "Anton", "Archivo Black", "Oswald", "Bungee", "Montserrat", "Poppins", "Inter",
        "Space Grotesk", "Syne", "Playfair Display", "DM Serif Display", "Abril Fatface", "Caveat",
        "Permanent Marker", "Pacifico", "Lobster", "Righteous"]
    assert len(GOOGLE_FONTS_COMMIT) == 40
    for c in CURATED:
        assert c.folder.split("/")[0] == ("apache" if c.license == "Apache-2.0" else "ofl")
        assert c.tags and c.roles and all(len(f.sha256) == 64 for f in c.files)
    assert next(c for c in CURATED if c.id == "permanent-marker").license == "Apache-2.0"


def test_parse_metadata():
    assert parse_metadata(METADATA) == ("sans_serif", 'Copyright 2026 The "Test" Authors')
    assert parse_metadata("") == (None, "")


def test_sync_installs_verifies_and_is_idempotent(tmp_path: Path, repo):
    curated, get, calls, _ = repo
    root = tmp_path / "fonts"
    report = sync_fonts(root, get=get, curated=curated)
    assert report.installed == ["test-display", "test-sans"]
    cat = load_catalog(root)
    assert cat.google_fonts_commit == GOOGLE_FONTS_COMMIT
    sans = find_family(cat, "test sans")
    assert [(f.weight, f.ass_name, f.ass_bold) for f in sans.files] == [
        (400, "Test Sans", False), (700, "Test Sans", True), (900, "Test Sans Black", False)]
    assert sans.files[0].path == "google/test-sans/TestSans-Regular.ttf"
    assert sans.files[1].instance == {"wght": 700.0}
    assert (sans.license, sans.category, sans.copyright) == ("OFL-1.1", "sans_serif", 'Copyright 2026 The "Test" Authors')
    assert (root / sans.license_file).read_text() == "SIL OPEN FONT LICENSE"
    for f in sans.files:
        assert sha256_bytes(font_path(root, f.path).read_bytes()) == f.sha256
    assert sorted(p.name for p in root.iterdir()) == ["fonts.json", "google"]  # no staging left behind
    n = len(calls)
    assert sync_fonts(root, get=get, curated=curated).unchanged == ["test-display", "test-sans"]
    assert len(calls) == n  # nothing downloaded the second time
    font_path(root, sans.files[0].path).write_bytes(b"corrupt")
    assert sync_fonts(root, get=get, curated=curated).installed == ["test-sans"]  # repaired


def test_sync_refuses_a_tampered_download(tmp_path: Path, repo):
    curated, get, _, files = repo
    root = tmp_path / "fonts"
    sync_fonts(root, get=get, curated=curated)
    before = (root / "google/test-display/TestDisplay-Regular.ttf").read_bytes()
    files["ofl/testdisplay/TestDisplay-Regular.ttf"] = b"evil" + before[4:]
    with pytest.raises(FontError, match="sha256 mismatch"):
        sync_fonts(root, get=get, curated=curated, force=True)
    assert (root / "google/test-display/TestDisplay-Regular.ttf").read_bytes() == before  # old install intact
    assert not [p for p in root.iterdir() if p.name.startswith(".")]


def test_sync_keeps_user_fonts_and_protects_synced_names(tmp_path: Path, repo):
    curated, get, _, _ = repo
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "mine.ttf", family="Mine"), ["calm"], ["body"])
    sync_fonts(root, get=get, curated=curated)
    assert {f.id for f in load_catalog(root).families} == {"mine", "test-display", "test-sans"}
    with pytest.raises(FontError, match="synced Google Fonts family"):
        add_font(root, make_font(tmp_path / "s.ttf", family="Test Sans"), [], [])


@pytest.mark.network
@pytest.mark.skipif(not os.environ.get("EDITZ_NETWORK_TESTS"), reason="set EDITZ_NETWORK_TESTS=1")
def test_real_sync_of_the_curated_set(tmp_path: Path):
    """Downloads ~10 MB from GitHub at the pinned commit and checks every pinned sha256 (about a minute)."""
    root = tmp_path / "fonts"
    report = sync_fonts(root)
    assert len(report.installed) == len(CURATED)
    cat = load_catalog(root)
    assert [f.ass_name for f in find_family(cat, "Montserrat").files][-1] == "Montserrat Black"
    assert find_family(cat, "Permanent Marker").license == "Apache-2.0"
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_fonts_sync.py -q`
Expected: FAIL with `ImportError: cannot import name 'CURATED' from 'editz.fonts'`

- [ ] **Step 4: Implement**

In `editz/fonts.py`, replace the standard-library imports at the top:

```python
import hashlib
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal
```

with:

```python
import hashlib
import io
import os
import re
import shutil
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal
```

Then append to the end of `editz/fonts.py`:

```python
# ---- The curated Google Fonts set and `editz fonts sync` --------------------------------------------------

GOOGLE_FONTS_REPO = "https://github.com/google/fonts"
GOOGLE_FONTS_COMMIT = "47d54ca1ebb14fd864695f1d39dc734f39017c33"  # main, 2026-10-16
RAW_URL = "https://raw.githubusercontent.com/google/fonts/{commit}/{path}"
HTTP_TIMEOUT = 60
Getter = Callable[[str], bytes]


@dataclass(frozen=True)
class CuratedFile:
    name: str  # file name in the repo folder
    sha256: str  # of the file at GOOGLE_FONTS_COMMIT
    instances: tuple[int, ...] = ()  # variable font: weights to instantiate; () = a static file, used as is


@dataclass(frozen=True)
class Curated:
    id: str
    family: str
    folder: str  # e.g. "ofl/bebasneue"
    files: tuple[CuratedFile, ...]
    tags: tuple[Mood, ...]
    roles: tuple[Role, ...]
    license: License = "OFL-1.1"

    @property
    def license_file(self) -> str:
        return "LICENSE.txt" if self.license == "Apache-2.0" else "OFL.txt"


def _f(name: str, sha: str, *weights: int) -> CuratedFile:
    return CuratedFile(name, sha, tuple(weights))


# The spec's starting set. sha256 values are of the files at GOOGLE_FONTS_COMMIT (checked 2026-10-18).
CURATED: tuple[Curated, ...] = (
    Curated("bebas-neue", "Bebas Neue", "ofl/bebasneue", (
        _f("BebasNeue-Regular.ttf", "08e4623805102d819f58601e46e345648846075e363b2ceb23313c2d1c83ec73"),),
        ("bold", "energetic", "minimal"), ("display",)),
    Curated("anton", "Anton", "ofl/anton", (
        _f("Anton-Regular.ttf", "a4ba3a92350ebb031da0cb47630ac49eb265082ca1bc0450442f4a83ab947cab"),),
        ("bold", "energetic"), ("display",)),
    Curated("archivo-black", "Archivo Black", "ofl/archivoblack", (
        _f("ArchivoBlack-Regular.ttf", "dd9a89a019b4849f66ab75455fe7bdf931311042cbb0f0f97acc061539703180"),),
        ("bold", "adventurous"), ("display",)),
    Curated("oswald", "Oswald", "ofl/oswald", (
        _f("Oswald[wght].ttf", "5b38c246e255a12f5712d640d56bcced0472466fc68983d2d0410ec0457c2817", 400, 500, 600, 700),),
        ("bold", "adventurous", "minimal"), ("display", "body")),
    Curated("bungee", "Bungee", "ofl/bungee", (
        _f("Bungee-Regular.ttf", "c4f5361ce120af3e6b9156d0bf379fa19cda2ea0cd18ac01fd99596c6bf66e3f"),),
        ("bold", "playful", "energetic"), ("display",)),
    Curated("montserrat", "Montserrat", "ofl/montserrat", (
        _f("Montserrat[wght].ttf", "0f7b311b2f3279e4eef9b2f968bcdbab6e28f4daeb1f049f4f278a902bcd82f7",
           400, 500, 600, 700, 800, 900),),
        ("minimal", "calm", "adventurous"), ("display", "body")),
    Curated("poppins", "Poppins", "ofl/poppins", (
        _f("Poppins-Regular.ttf", "7e65201e9b79159e2300267cc885e16c8dcef2424cdfa09a29bfb0980a94a7ba"),
        _f("Poppins-Medium.ttf", "90373e7d838d32468438fc3e152dca0bdb12edcab99ea639f158790b1ba1fd05"),
        _f("Poppins-SemiBold.ttf", "d3bf1bdaf0550e83da9ac0b1d1d9fe6db086835a83aa28578e609a394b9a0286"),
        _f("Poppins-Bold.ttf", "983676516167748b74de6f4771fb384c664fd913acb8b471122ecacf5da5ea6c"),
        _f("Poppins-ExtraBold.ttf", "f2ab17c1a63a0ecc12c2461848fc8a469395e3cd2d641803e889c643d9f958e1"),
        _f("Poppins-Black.ttf", "d82aaaf98a9283f9a8edd24e51173337d8eaf09e25cd3d98831f8ec8461748a1")),
        ("minimal", "playful"), ("display", "body")),
    Curated("inter", "Inter", "ofl/inter", (
        _f("Inter[opsz,wght].ttf", "29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031",
           400, 500, 600, 700, 800, 900),),
        ("minimal", "calm"), ("body",)),
    Curated("space-grotesk", "Space Grotesk", "ofl/spacegrotesk", (
        _f("SpaceGrotesk[wght].ttf", "acad6de1fc93436f5c0f1f4137751ef04f1aea3063e7036535970ffcfbd79f72", 400, 500, 700),),
        ("minimal", "energetic"), ("display", "body")),
    Curated("syne", "Syne", "ofl/syne", (
        _f("Syne[wght].ttf", "ce5ac77142a65cab2248a1a2ebb740b1d4d9c20b52488877d3ff664d1356104a", 400, 600, 700, 800),),
        ("bold", "elegant", "adventurous"), ("display",)),
    Curated("playfair-display", "Playfair Display", "ofl/playfairdisplay", (
        _f("PlayfairDisplay[wght].ttf", "c40f2293766a503bc70cce9e512ef844a4ccb7cbcde792fe2ea31d191917d8d6",
           400, 700, 900),),
        ("elegant", "calm"), ("display",)),
    Curated("dm-serif-display", "DM Serif Display", "ofl/dmserifdisplay", (
        _f("DMSerifDisplay-Regular.ttf", "8cc3643535edf039aa5d95440a8542735e9197e4f4b8d9303e980fefbf5ab616"),),
        ("elegant",), ("display",)),
    Curated("abril-fatface", "Abril Fatface", "ofl/abrilfatface", (
        _f("AbrilFatface-Regular.ttf", "5971d4a3758a922a9fedc7f6fb825a96341a2e718c45a4b2c9a6b417c8c4dbe9"),),
        ("elegant", "bold"), ("display",)),
    Curated("caveat", "Caveat", "ofl/caveat", (
        _f("Caveat[wght].ttf", "0bdb6b660482d31531b3945849fba5916b3ef8695da7024a9e6b9ee3c4157988", 400, 700),),
        ("playful", "calm"), ("display",)),
    Curated("permanent-marker", "Permanent Marker", "apache/permanentmarker", (
        _f("PermanentMarker-Regular.ttf", "28f82c8a7943cb8e9d599f8554da1d4fc75dbcf69b9885ad6c0611d20c6946c5"),),
        ("playful", "energetic", "adventurous"), ("display",), license="Apache-2.0"),
    Curated("pacifico", "Pacifico", "ofl/pacifico", (
        _f("Pacifico-Regular.ttf", "5b6c0d5334a7bf77dea52b975c5a0c408878c0f7115ed5b6fb151f634b7bf701"),),
        ("playful", "calm"), ("display",)),
    Curated("lobster", "Lobster", "ofl/lobster", (
        _f("Lobster-Regular.ttf", "d6568e697fd50cedc0be04d8aae4127fe95add607e7bff954ca88604be80c205"),),
        ("playful", "elegant"), ("display",)),
    Curated("righteous", "Righteous", "ofl/righteous", (
        _f("Righteous-Regular.ttf", "2ffb3fe5c27d7e6571210b800448c4e234e651b46c6b4426c1bb567e5341348a"),),
        ("bold", "playful", "energetic"), ("display",)),
)


@dataclass
class SyncReport:
    installed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)



def parse_metadata(text: str) -> tuple[str | None, str]:
    """(category, copyright) from a google/fonts METADATA.pb (protobuf text format)."""
    cat = re.search(r'^category:\s*"([^"]*)"', text, re.M)
    cp = re.search(r'copyright:\s*"((?:[^"\\]|\\.)*)"', text)
    copyright_ = re.sub(r"\\(.)", r"\1", cp.group(1)) if cp else ""
    return (cat.group(1).lower() if cat else None), copyright_


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "editz-fonts-sync"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return r.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FontError(f"download failed: {url}: {e}") from e


def _family_ok(root: Path, fam: FontFamily | None, cur: Curated) -> bool:
    """Is this synced family already installed exactly as pinned (no download needed)?"""
    if fam is None or fam.source != "google-fonts":
        return False
    want = {f"{cur.folder}/{cf.name}@{cf.sha256}" for cf in cur.files}
    if {f.origin for f in fam.files} != want:
        return False
    for f in fam.files:
        p = font_path(root, f.path)
        if not p.is_file() or sha256_bytes(p.read_bytes()) != f.sha256:
            return False
    return True


def _install_family(root: Path, cur: Curated, get: Getter, commit: str) -> FontFamily:
    def fetch(name: str) -> bytes:
        return get(RAW_URL.format(commit=commit, path=f"{cur.folder}/{name}"))

    staging = root / f".staging-{cur.id}"
    shutil.rmtree(staging, ignore_errors=True)
    rel_dir = f"google/{cur.id}"
    files: list[FontFile] = []
    try:
        category, copyright_ = parse_metadata(fetch("METADATA.pb").decode("utf-8", "replace"))
        _write(staging / cur.license_file, fetch(cur.license_file))
        for cf in cur.files:
            data = fetch(cf.name)
            if sha256_bytes(data) != cf.sha256:
                raise FontError(f"{cur.folder}/{cf.name}: sha256 mismatch (got {sha256_bytes(data)[:12]}..., "
                                f"pinned {cf.sha256[:12]}...); refusing to install")
            origin = f"{cur.folder}/{cf.name}@{cf.sha256}"
            outputs = ([(w, instantiate(data, cur.family, w), {"wght": float(w)}) for w in cf.instances]
                       if cf.instances else [(None, data, None)])
            for w, blob, inst in outputs:
                info = font_info(blob)
                weight = w or info["weight"]
                fname = (f"{cur.family.replace(' ', '')}-{WEIGHT_NAMES.get(weight, weight)}.ttf"
                         if cf.instances else cf.name)
                _write(staging / fname, blob)
                files.append(FontFile(path=f"{rel_dir}/{fname}", weight=weight, italic=info["italic"],
                                      ass_name=info["legacy_family"], ass_bold=info["bold"],
                                      sha256=sha256_bytes(blob), origin=origin, instance=inst))
        final = root / "google" / cur.id
        old = root / f".old-{cur.id}"
        shutil.rmtree(old, ignore_errors=True)
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists():
            final.rename(old)
        try:
            staging.rename(final)
        except OSError:
            if old.exists():
                old.rename(final)  # put the previous install back
            raise
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return FontFamily(id=cur.id, family=cur.family, category=category, tags=list(cur.tags), roles=list(cur.roles),
                      license=cur.license, copyright=copyright_, license_file=f"{rel_dir}/{cur.license_file}",
                      source="google-fonts", files=sorted(files, key=lambda f: f.weight))


def sync_fonts(root: Path, get: Getter = http_get, curated: tuple[Curated, ...] = CURATED,
               commit: str = GOOGLE_FONTS_COMMIT, force: bool = False) -> SyncReport:
    """Install (or verify) the curated families; user fonts in the catalog are kept. The catalog is saved after
    each family, so an interrupted sync keeps what it finished."""
    root.mkdir(parents=True, exist_ok=True)
    catalog = load_catalog(root)
    report = SyncReport()
    for cur in curated:
        existing = next((f for f in catalog.families if f.id == cur.id), None)
        if not force and _family_ok(root, existing, cur):
            report.unchanged.append(cur.id)
            continue
        fam = _install_family(root, cur, get, commit)
        catalog.families = [f for f in catalog.families if f.id != cur.id] + [fam]
        catalog.google_fonts_commit = commit
        save_catalog(root, catalog)
        report.installed.append(cur.id)
    return report
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_fonts_sync.py tests/test_fonts.py -q`
Expected: PASS (`11 passed, 1 skipped`)

- [ ] **Step 6: Optional: the real download**

Run: `EDITZ_NETWORK_TESTS=1 uv run pytest tests/test_fonts_sync.py -m network -q`
Optional (needs the internet, ~1 minute): the real download of all 18 families. Expected: `1 passed, 5 deselected`.

- [ ] **Step 7: Commit**

```bash
git add editz/fonts.py tests/test_fonts_sync.py
git commit -m "feat: fonts sync of the curated set from google/fonts at a pinned commit"
```

---

### Task 12: ASS documents: styles, layout, entry animations

**Files:**
- Create: `editz/ass.py`
- Test: `tests/test_ass.py`

- [ ] **Step 1: Decisions — ASS/libass, not drawtext**

- **Renderer: ASS through libass** (ffmpeg's `ass` filter), for both this preview and Plan 2d's `compose`. drawtext can't do per-character karaoke reveals, transforms (`\t`), moves or fades on one event; ASS does all of them in the file, so the entry animations (pop, slide, typewriter, fade) live in data that a preview and the final render share.
- **Checked: Homebrew's `ffmpeg` 9.0.1 at /opt/homebrew/bin has neither libass nor freetype** (no `ass`, `subtitles` or `drawtext` filters; its configure line has no `--enable-libass`/`--enable-libfreetype`/`--enable-libfontconfig`). Homebrew's keg-only `ffmpeg-full` (9.0.2, depends on libass, freetype, fontconfig, harfbuzz) has them and installs beside the normal one at `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg`. Everything else in editz keeps using the normal `ffmpeg`; only text rendering needs the libass build (Task 13 resolves it). PyAV's bundled ffmpeg has no libass either.
- Sizes are ASS font sizes in output pixels (`PlayResX/Y` = frame size, `ScaledBorderAndShadow: yes`). Spec minimums hook ≥ 72, captions (and CTA) ≥ 48 at 1080×1920, scaled with the frame height; defaults hook 96, caption 56, CTA 64.
- **Size model** (VSFilter/libass): a font size S makes usWinAscent + usWinDescent = S px, so an em is `S · upem / (winAscent + winDescent)` px and a line is ~S tall. Width = sum of advance widths (no kerning: slightly wide, the safe side). editz wraps lines itself and sets `WrapStyle: 2` (libass never re-wraps), so the computed box is the rendered box. Task 13's libass test checks this model against real rendering.
- Layout places the block (plus outline/box padding and shadow) inside the safe rect: `top`/`bottom` touch the safe edges, `middle` centres, `(x, y)` fractions are clamped inside; `align` left/center/right anchors with `\an4/5/6` at the block's vertical centre. The result reports `inside` and `overflow`.
- Styles: `outline` (outline 7% of size), `shadow` (thin outline 2.5% + shadow 6%), `box` (`BorderStyle 3`, the box drawn in OutlineColour at alpha 0x40 with padding 22% of size). Colours `&HAABBGGRR`.
- User text is made literal (`{`/`}` → parentheses, `\` → U+29F5) so it can't inject override tags.
- Entry animations (240 ms): `fade` `\fad`, `pop` scale 70% → 108% → 100% with `\t`, `slide` `\move` up 60 px + half fade, `typewriter` per-character `\ko` with an invisible secondary colour. Plan 2d times events to beats; the preview renders after the animation has finished.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_ass.py`:

```python
"""ASS output: structure checks (not pixels), plus layout maths on a font with known metrics."""
from pathlib import Path

import pytest
from fontfix import make_font

from editz.ass import (
    Event, Laid, ass_colour, ass_time, default_size, document, escape, layout, load_metrics, min_size, style_for,
    wrap,
)
from editz.config import SafeZone
from editz.platforms import safe_rect

FRAME = (1080, 1920)
RECT = safe_rect(SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15), *FRAME)  # x 65..918, y 269..1498


@pytest.fixture
def metrics(tmp_path: Path):
    # every glyph 600 units wide, upem 1000, win ascent+descent 1200 -> at size 120 an em is 100 px
    return load_metrics(make_font(tmp_path / "t.ttf"))


def test_sizes_scale_with_frame_height():
    assert (min_size("hook", 1920), min_size("caption", 1920), default_size("hook", 1920)) == (72, 48, 96)
    assert (min_size("hook", 960), default_size("caption", 960)) == (36, 28)


def test_metrics_follow_vsfilter_sizing(metrics):
    assert metrics.em_px(120) == 100
    assert metrics.width("AB", 120) == 120  # 2 x 600 units at 0.1 px/unit
    assert metrics.missing("ABé Z") == ["é"]


def test_wrap(metrics):
    assert wrap(metrics, "AAAA BBBB CC", 120, 500) == ["AAAA", "BBBB CC"]  # 60 px a char: 9 chars = 540
    assert wrap(metrics, "AAAA BBBB CC", 120, 540) == ["AAAA BBBB", "CC"]
    assert wrap(metrics, "AA BB CC", 120, 1000) == ["AA BB CC"]
    assert wrap(metrics, "one\ntwo", 120, 1000) == ["one", "two"]
    assert wrap(metrics, "AAAAAAAAAAAA", 120, 300) == ["AAAAAAAAAAAA"]  # an over-long word keeps its own line


def test_layout_positions_inside_safe_rect(metrics):
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    assert style.outline == 6.7
    top = layout(metrics, "HELLO", 96, style, RECT, FRAME, "top")
    assert top.an == 5 and top.inside and not top.overflow
    assert top.box[1] == pytest.approx(RECT.y0)  # touches the safe top edge
    assert top.x == pytest.approx((RECT.x0 + RECT.x1) / 2)
    bottom = layout(metrics, "HELLO", 96, style, RECT, FRAME, "bottom")
    assert bottom.box[3] == pytest.approx(RECT.y1)
    middle = layout(metrics, "HELLO", 96, style, RECT, FRAME, "middle")
    assert middle.y == pytest.approx((RECT.y0 + RECT.y1) / 2)


def test_layout_clamps_free_positions_and_aligns(metrics):
    style = style_for("box", 56, "#FFFFFF", "#101010")
    laid = layout(metrics, "HI", 56, style, RECT, FRAME, (0.99, 0.01))
    assert laid.inside and laid.box[2] == pytest.approx(RECT.x1) and laid.box[1] == pytest.approx(RECT.y0)
    left = layout(metrics, "HI", 56, style, RECT, FRAME, "top", align="left")
    assert left.an == 4 and left.box[0] == pytest.approx(RECT.x0) and left.x == pytest.approx(RECT.x0 + style.outline)
    right = layout(metrics, "HI", 56, style, RECT, FRAME, "top", align="right")
    assert right.an == 6 and right.box[2] == pytest.approx(RECT.x1)


def test_layout_reports_overflow(metrics):
    style = style_for("outline", 200, "#FFFFFF", "#101010")
    laid = layout(metrics, "WWWWWWWWWWWWWWW", 200, style, RECT, FRAME, "middle")
    assert laid.overflow and not laid.inside


def test_colours_times_escaping():
    assert ass_colour("#FF8000") == "&H000080FF"
    assert ass_colour("#101010", 0x40) == "&H40101010"
    with pytest.raises(ValueError):
        ass_colour("red")
    assert ass_time(0) == "0:00:00.00" and ass_time(83.456) == "0:01:23.46" and ass_time(3600) == "1:00:00.00"
    assert escape(r"{\b1}50% off\N") == "(⧵b1)50% off⧵N"


def _laid(lines=("HELLO", "WORLD")) -> Laid:
    return Laid(list(lines), 5, 540.0, 960.0, (100.0, 900.0, 980.0, 1020.0), True, False)


def test_document_structure():
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    box = style_for("box", 56, "#101010", "#FFFFFF")
    doc = document(FRAME, {"hook": ("Anton", 96, False, style), "caption": ("Inter", 56, True, box)},
                   [Event("hook", _laid(), 0, 2.5), Event("caption", _laid(["x"]), 2.5, 5)])
    lines = doc.splitlines()
    assert lines[0] == "[Script Info]"
    for key in ("ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 2",
                "ScaledBorderAndShadow: yes"):
        assert key in lines
    fmt = next(line for line in lines if line.startswith("Format: Name,")).removeprefix("Format: ").split(", ")
    styles = [line.removeprefix("Style: ").split(",") for line in lines if line.startswith("Style: ")]
    assert len(fmt) == 23 and all(len(s) == 23 for s in styles)
    hook = dict(zip(fmt, styles[0]))
    assert (hook["Name"], hook["Fontname"], hook["Fontsize"], hook["Bold"], hook["BorderStyle"]) == (
        "hook", "Anton", "96", "0", "1")
    assert (hook["PrimaryColour"], hook["OutlineColour"], hook["Outline"]) == ("&H00FFFFFF", "&H00101010", "6.7")
    cap = dict(zip(fmt, styles[1]))
    assert (cap["Bold"], cap["BorderStyle"], cap["OutlineColour"]) == ("-1", "3", "&H40FFFFFF")
    events = [line for line in lines if line.startswith("Dialogue: ")]
    assert events[0] == r"Dialogue: 0,0:00:00.00,0:00:02.50,hook,,0,0,0,,{\an5\pos(540,960)}HELLO\NWORLD"
    efmt = next(line for line in lines if line.startswith("Format: Layer")).removeprefix("Format: ").split(", ")
    assert len(efmt) == 10 and all(len(e.removeprefix("Dialogue: ").split(",", 9)) == 10 for e in events)


@pytest.mark.parametrize(("animation", "expect"), [
    ("fade", r"{\an5\pos(540,960)\fad(240,0)}HI"),
    ("pop", r"{\an5\pos(540,960)\fscx70\fscy70\t(0,160,\fscx108\fscy108)\t(160,240,\fscx100\fscy100)}HI"),
    ("slide", r"{\an5\move(540,1020,540,960,0,240)\fad(120,0)}HI"),
    ("typewriter", r"{\an5\pos(540,960)\2a&HFF&}{\ko24}H{\ko24}I"),
])
def test_entry_animations(animation, expect):
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    doc = document(FRAME, {"hook": ("Anton", 96, False, style)}, [Event("hook", _laid(["HI"]), 0, 2, animation)])
    assert doc.splitlines()[-1].endswith(",," + expect)
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_ass.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.ass'`

- [ ] **Step 4: Implement `editz/ass.py`**

Create `editz/ass.py`:

```python
"""ASS (Advanced SubStation Alpha) text for libass: styles, layout, events.

Shared by `editz text-preview` (Plan 2c) and `editz compose` (Plan 2d), so a preview is rendered by exactly the
same ASS + libass path as the final video.

Sizes are in pixels of the output frame (PlayResX/Y = frame size). The spec's minimums (hook >= 72 px,
captions >= 48 px at 1080x1920) are ASS font sizes, scaled with the frame height. libass sizes fonts the way
VSFilter does: a font size of S makes the font's Windows ascent + descent (OS/2 usWinAscent + usWinDescent)
S pixels tall, so one em is S * unitsPerEm / (winAscent + winDescent) pixels and a line is about S tall.
Text width is measured from the font's advance widths (no kerning: slightly wide, which is the safe side).
editz breaks lines itself (WrapStyle 2 = no libass wrapping) so the layout here is the layout rendered.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fontTools.ttLib import TTFont

from editz.platforms import SafeRect

Role = Literal["hook", "caption", "cta"]
Preset = Literal["outline", "shadow", "box"]
Align = Literal["left", "center", "right"]
Animation = Literal["none", "pop", "slide", "fade", "typewriter"]
Position = Literal["top", "middle", "bottom"] | tuple[float, float]

REFERENCE_HEIGHT = 1920
MIN_SIZE: dict[str, int] = {"hook": 72, "caption": 48, "cta": 48}
DEFAULT_SIZE: dict[str, int] = {"hook": 96, "caption": 56, "cta": 64}
BOX_ALPHA = 0x40  # ASS alpha: 0x00 opaque .. 0xFF invisible; 0x40 = 75% opaque (contrast.BOX_OPACITY)
ANIMATION_MS = 240


def min_size(role: str, frame_height: int) -> int:
    return round(MIN_SIZE[role] * frame_height / REFERENCE_HEIGHT)


def default_size(role: str, frame_height: int) -> int:
    return round(DEFAULT_SIZE[role] * frame_height / REFERENCE_HEIGHT)


@dataclass(frozen=True)
class Metrics:
    upem: int
    win_height: int  # usWinAscent + usWinDescent
    advances: dict[int, int]  # codepoint -> advance width (font units)
    fallback: int  # advance used for characters the font lacks

    def em_px(self, size: float) -> float:
        return size * self.upem / self.win_height

    def width(self, text: str, size: float) -> float:
        units = sum(self.advances.get(ord(c), self.fallback) for c in text)
        return units * self.em_px(size) / self.upem

    def missing(self, text: str) -> list[str]:
        return sorted({c for c in text if ord(c) not in self.advances and not c.isspace()})


@lru_cache(maxsize=64)
def load_metrics(path: Path) -> Metrics:
    font = TTFont(str(path), lazy=True)
    upem = font["head"].unitsPerEm
    os2 = font["OS/2"]
    win = os2.usWinAscent + os2.usWinDescent
    if win <= 0:
        win = font["hhea"].ascent - font["hhea"].descent
    hmtx = font["hmtx"]
    advances = {cp: hmtx[name][0] for cp, name in font.getBestCmap().items()}
    fallback = hmtx[".notdef"][0] if ".notdef" in hmtx.metrics else upem // 2
    return Metrics(upem, win, advances, fallback)


def wrap(metrics: Metrics, text: str, size: float, max_width: float) -> list[str]:
    """Greedy word wrap; explicit newlines are kept. A word wider than max_width gets a line of its own."""
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        line = ""
        for word in para.split():
            trial = f"{line} {word}" if line else word
            if line and metrics.width(trial, size) > max_width:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
    return lines


@dataclass(frozen=True)
class TextStyle:
    """How a text item is drawn (colours are '#RRGGBB')."""

    preset: Preset
    text_colour: str
    outline_colour: str
    outline: float  # px: outline thickness, or the box padding for the box preset
    shadow: float  # px


def style_for(preset: Preset, size: float, text_colour: str, outline_colour: str) -> TextStyle:
    if preset == "outline":
        return TextStyle(preset, text_colour, outline_colour, max(2.0, round(size * 0.07, 1)), 0.0)
    if preset == "shadow":
        return TextStyle(preset, text_colour, outline_colour, max(1.0, round(size * 0.025, 1)),
                    max(2.0, round(size * 0.06, 1)))
    return TextStyle(preset, text_colour, outline_colour, max(8.0, round(size * 0.22, 1)), 0.0)


@dataclass(frozen=True)
class Laid:
    lines: list[str]
    an: int  # ASS \an alignment (numpad layout)
    x: float
    y: float
    box: tuple[float, float, float, float]  # visible extent incl. outline/box/shadow: x0, y0, x1, y1
    inside: bool  # whether the box fits inside the safe rect
    overflow: bool  # a line is wider than the allowed width


def layout(metrics: Metrics, text: str, size: float, style: TextStyle, rect: SafeRect, frame: tuple[int, int],
           position: Position = "middle", align: Align = "center", max_width: float = 1.0) -> Laid:
    """Wrap and place a text block inside the safe rect (see the module docstring for the size model)."""
    width, height = frame
    pad = style.outline + style.shadow
    allowed = (rect.width - 2 * pad) * max_width
    lines = wrap(metrics, text, size, allowed)
    block_w = max((metrics.width(line, size) for line in lines), default=0.0)
    block_h = size * len(lines)
    half_w, half_h = block_w / 2 + pad, block_h / 2 + pad
    if isinstance(position, tuple):
        cx = min(max(position[0] * width, rect.x0 + half_w), rect.x1 - half_w)
        cy = min(max(position[1] * height, rect.y0 + half_h), rect.y1 - half_h)
    else:
        cy = {"top": rect.y0 + half_h, "middle": (rect.y0 + rect.y1) / 2, "bottom": rect.y1 - half_h}[position]
        cx = (rect.x0 + rect.x1) / 2
    if align == "left":
        cx = rect.x0 + half_w if not isinstance(position, tuple) else cx
    elif align == "right":
        cx = rect.x1 - half_w if not isinstance(position, tuple) else cx
    box = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
    col = {"left": 0, "center": 1, "right": 2}[align]
    an = 4 + col  # middle row: \an4/5/6, anchored at the block's vertical centre
    x = {"left": box[0] + pad, "center": cx, "right": box[2] - pad}[align]
    return Laid(lines, an, round(x, 1), round(cy, 1), tuple(round(v, 1) for v in box),
                rect.contains(*box), any(metrics.width(line, size) > allowed + 0.5 for line in lines))


def ass_colour(hex_rgb: str, alpha: int = 0) -> str:
    """'#RRGGBB' -> '&HAABBGGRR' (ASS stores blue first; alpha 0 = opaque)."""
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"colour must be #RRGGBB, got {hex_rgb!r}")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def escape(text: str) -> str:
    """Make user text literal for ASS: braces would start override blocks and '\\' would start tags."""
    return text.replace("\\", "⧵").replace("{", "(").replace("}", ")")


def ass_time(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


@dataclass(frozen=True)
class Event:
    style: str  # style name
    laid: Laid
    start: float
    end: float
    animation: Animation = "none"


def _entry_tags(ev: Event) -> tuple[str, list[str]]:
    """Override tags for the entry animation, and the (possibly per-character) text."""
    x, y = ev.laid.x, ev.laid.y
    text = r"\N".join(escape(line) for line in ev.laid.lines)
    ms = ANIMATION_MS
    if ev.animation == "slide":
        return rf"\move({x:g},{y + 60:g},{x:g},{y:g},0,{ms})\fad({ms // 2},0)", [text]
    tags = rf"\pos({x:g},{y:g})"
    if ev.animation == "fade":
        return tags + rf"\fad({ms},0)", [text]
    if ev.animation == "pop":
        return tags + rf"\fscx70\fscy70\t(0,{ms * 2 // 3},\fscx108\fscy108)\t({ms * 2 // 3},{ms},\fscx100\fscy100)", [text]
    if ev.animation == "typewriter":
        chars = [c for line in ev.laid.lines for c in line] or [""]
        per_cs = max(1, round(ms * 2 / 10 / len(chars)))  # whole text revealed in ~2x the entry time
        parts = []
        for i, line in enumerate(ev.laid.lines):
            if i:
                parts.append(r"\N")
            parts += [rf"{{\ko{per_cs}}}{escape(c)}" for c in line]
        return tags + r"\2a&HFF&", ["".join(parts)]
    return tags, [text]


def document(frame: tuple[int, int], styles: dict[str, tuple[str, float, bool, TextStyle]], events: list[Event]) -> str:
    """A complete .ass file. styles: name -> (Fontname, size, bold, TextStyle)."""
    w, h = frame
    out = ["[Script Info]", "; written by editz", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
           "WrapStyle: 2", "ScaledBorderAndShadow: yes", "YCbCr Matrix: None", "", "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
           "MarginL, MarginR, MarginV, Encoding"]
    for name, (fontname, size, bold, st) in styles.items():
        boxed = st.preset == "box"
        back = ass_colour(st.outline_colour, 0x80)
        outline_c = ass_colour(st.outline_colour, BOX_ALPHA if boxed else 0)
        out.append(f"Style: {name},{fontname},{size:g},{ass_colour(st.text_colour)},{ass_colour(st.text_colour)},"
                   f"{outline_c},{back},{-1 if bold else 0},0,0,0,100,100,0,0,{3 if boxed else 1},"
                   f"{st.outline:g},{st.shadow:g},5,0,0,0,1")
    out += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for ev in events:
        tags, (text,) = _entry_tags(ev)
        out.append(f"Dialogue: 0,{ass_time(ev.start)},{ass_time(ev.end)},{ev.style},,0,0,0,,"
                   f"{{\\an{ev.laid.an}{tags}}}{text}")
    return "\n".join(out) + "\n"
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_ass.py -q`
Expected: PASS (`12 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/ass.py tests/test_ass.py
git commit -m "feat: ASS writer with safe-zone layout and entry animations"
```

---

### Task 13: text-preview: contrast, ASS and libass rendering

**Files:**
- Create: `editz/textpreview.py`
- Test: `tests/test_textpreview.py`

- [ ] **Step 1: Decisions**

- `libass_ffmpeg()` picks the renderer: `[text] ffmpeg` if set, else `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg` if it exists, else `ffmpeg` on PATH — the first whose `-filters` lists `ass`. Otherwise a `TextError` says exactly what to install. Plan 2d's compose must use the same function.
- Per item: place once with the box padding (the largest footprint) to choose the sample region, `pick` colours, then lay out again with the chosen style. The still is cover-scaled to the frame size (default 1080×1920) before sampling, exactly as it is rendered.
- Render: `[cover] → [safe-zone overlay] → setpts=PTS+1.0/TB → ass=filename=…:fontsdir=…`. `setpts` puts the still 1 s into the events so entry animations are finished. `fontsdir` is a temp folder holding symlinks to **only** the fonts this preview uses (libass loads every font in the folder; a stale or wrong match is less likely with two files than with fifty). The `.ass` and font folder live in a `tempfile` dir, whose paths pass `filter_path`.
- `--show-safe-zone` tints the unsafe margins red and outlines the safe rect (drawbox, under the text).
- `render=False` (`--no-render`) does layout, contrast and the `.ass` without libass, so agents and tests can use text-preview on a machine without ffmpeg-full.
- The report per item: text, wrapped lines, family, font file, ASS Fontname/Bold/weight, size and minimum, style, box, `inside_safe_zone`, `overflow`, contrast (`text`, `outline`, luminances, ratio, box) and `contrast_ok`, plus `missing_glyphs` if the font lacks characters.
- **The libass test is opt-in by availability** (marker `libass`, skipped when no ffmpeg with libass is found). It was **not run while writing this plan** (no libass build on this Mac, and installing ffmpeg-full would upgrade shared Homebrew dependencies under other running work). It checks what matters most: nothing is drawn outside the predicted box, the solid-block test font fills the box (a fallback system font would not), and the drawn width matches the size model to 10%. Run it after `brew install ffmpeg-full` (Task 15).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_textpreview.py`:

```python
import shutil
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font
from images import flat, needs_ffmpeg, split

from editz.config import Config, SafeZone
from editz.fonts import add_font, find_family, load_catalog
from editz.platforms import safe_rect
from editz.raster import read_rgb
from editz.textpreview import (
    FFMPEG_FULL, TextError, TextSpec, has_ass_filter, libass_ffmpeg, safe_zone_filter, text_preview,
)

ZONE = SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15)
FILTERS = b" T.C ass               V->V       Render ASS subtitles onto input video using the libass library.\n"
NO_ASS = b" T.. asendcmd          A->A       Send commands to filters.\n"


def _runner(with_ass: set[str]):
    def run(cmd, timeout, stdin):
        return 0, FILTERS if cmd[0] in with_ass else NO_ASS, ""
    return run


def test_has_ass_filter():
    assert has_ass_filter("x", _runner({"x"}))
    assert not has_ass_filter("x", _runner(set()))
    assert not has_ass_filter("x", lambda cmd, t, i: (127, b"", "not found"))


def test_libass_ffmpeg_resolution():
    full = str(FFMPEG_FULL)
    assert libass_ffmpeg(None, _runner({full, "ffmpeg"}), is_file=lambda p: True) == full
    assert libass_ffmpeg(None, _runner({"ffmpeg"}), is_file=lambda p: False) == "ffmpeg"
    assert libass_ffmpeg(Path("/opt/x/ffmpeg"), _runner({"/opt/x/ffmpeg"})) == "/opt/x/ffmpeg"
    with pytest.raises(TextError, match="brew install ffmpeg-full.*tried: .*ffmpeg-full/bin/ffmpeg, ffmpeg"):
        libass_ffmpeg(None, _runner(set()), is_file=lambda p: True)


def test_safe_zone_filter():
    f = safe_zone_filter(safe_rect(ZONE, 1080, 1920), 1080, 1920)
    assert f.split(",")[0] == "drawbox=x=0:y=0:w=1080:h=269:color=red@0.35:t=fill"
    assert f.split(",")[-1] == "drawbox=x=65:y=269:w=853:h=1229:color=yellow@0.9:t=3"
    assert f.count("drawbox") == 5


@pytest.fixture
def families(tmp_path: Path):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "Display.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "Body.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    cat = load_catalog(root)
    return root, find_family(cat, "Test Display"), find_family(cat, "Test Body")


def _preview(tmp_path, still, specs, root, **kw):
    return text_preview(still, tmp_path / "out.png", specs, Config(), root, ZONE, ["reels", "shorts", "tiktok"],
                        size=(108, 192), render=False, **kw)


@needs_ffmpeg
def test_contrast_follows_the_background(tmp_path: Path, families):
    root, display, body = families
    still = split(tmp_path / "split.png", "white", "black")
    report = _preview(tmp_path, still, [TextSpec("hook", "BIG", display, size=8, position="top"),
                                        TextSpec("caption", "small", body, size=6, position="bottom")], root,
                      ass_out=tmp_path / "t.ass")
    hook, cap = report["items"]
    assert (hook["contrast"]["text"], hook["style"], hook["contrast_ok"]) == ("#101010", "outline", True)
    assert (cap["contrast"]["text"], cap["style"]) == ("#FFFFFF", "outline")
    assert hook["inside_safe_zone"] and cap["inside_safe_zone"]
    assert (hook["ass_fontname"], hook["min_size"], report["out"]) == ("Test Display", 7, None)
    assert report["safe_rect"] == [6, 27, 92, 150]
    doc = (tmp_path / "t.ass").read_text()
    assert "Style: hook0,Test Display,8," in doc and "Style: caption1,Test Body,6," in doc


@needs_ffmpeg
def test_busy_background_gets_a_box_unless_forced(tmp_path: Path, families):
    root, display, _ = families
    still = tmp_path / "mid.png"
    flat(still, "0x777777")
    auto = _preview(tmp_path, still, [TextSpec("hook", "HI", display, size=8)], root)["items"][0]
    assert auto["style"] == "box" and auto["contrast"]["box"] and auto["contrast_ok"]
    forced = _preview(tmp_path, still, [TextSpec("hook", "HI", display, size=8, preset="shadow")], root)["items"][0]
    assert forced["style"] == "shadow" and not forced["contrast_ok"]


@needs_ffmpeg
def test_size_rules_and_missing_glyphs(tmp_path: Path, families):
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black")
    with pytest.raises(TextError, match="hook text must be at least 7 px"):
        _preview(tmp_path, still, [TextSpec("hook", "x", display, size=3)], root)
    item = _preview(tmp_path, still, [TextSpec("caption", "café", display)], root)["items"][0]
    assert item["size"] == 6 and item["missing_glyphs"] == ["é"]
    with pytest.raises(TextError, match="nothing to render"):
        _preview(tmp_path, still, [], root)


@needs_ffmpeg
def test_render_command_uses_only_the_fonts_it_needs(tmp_path: Path, families, monkeypatch):
    root, display, body = families
    still = flat(tmp_path / "b.png", "black", 108, 192)
    seen = {}

    def fake_run(cmd, timeout, stdin):
        if "-filters" in cmd:
            return 0, FILTERS, ""
        if cmd[0] == "/opt/libass/ffmpeg":
            vf = cmd[cmd.index("-vf") + 1]
            seen["vf"] = vf
            fonts_dir = Path(vf.split("fontsdir=")[1].split(",")[0])
            seen["fonts"] = sorted(p.name for p in fonts_dir.iterdir())
            Path(cmd[-1]).write_bytes(b"png")
            return 0, b"", ""
        from editz.raster import run_bytes
        return run_bytes(cmd, timeout, stdin)

    cfg = Config.model_validate({"text": {"ffmpeg": "/opt/libass/ffmpeg"}})
    report = text_preview(still, tmp_path / "o.png", [TextSpec("hook", "HI", display)], cfg, root, ZONE, ["reels"],
                          size=(108, 192), show_safe_zone=True, run=fake_run)
    assert report["renderer"] == "/opt/libass/ffmpeg" and (tmp_path / "o.png").read_bytes() == b"png"
    assert seen["fonts"] == ["f0.ttf"]
    assert "drawbox" in seen["vf"] and "setpts=PTS+1.0/TB" in seen["vf"] and ",ass=filename=" in seen["vf"]


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if shutil.which(c) and has_ass_filter(c):
            return c
    return None


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_libass_renders_the_catalog_font_inside_the_box(tmp_path: Path, families):
    """The test font draws every glyph as a solid block, so if libass picked a fallback font instead the
    text area would be far less filled."""
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black", 1080, 1920)
    report = text_preview(still, tmp_path / "o.png", [TextSpec("hook", "HHHH", display, size=120, preset="outline")],
                          Config(), root, ZONE, ["reels"], size=(1080, 1920))
    img = read_rgb(tmp_path / "o.png", 1080, 1920).mean(axis=2)
    x0, y0, x1, y1 = (int(v) for v in report["items"][0]["box"])
    inside = img[y0:y1, x0:x1]
    outside = img.copy()
    outside[y0:y1, x0:x1] = 0
    assert outside.max() < 0.05  # nothing drawn outside the predicted box
    assert (inside > 0.5).mean() > 0.35  # solid blocks: 4 x 500 x 700 units in a ~2400 x 1200 box
    lit_cols = np.nonzero((inside > 0.5).any(axis=0))[0]
    width = lit_cols[-1] - lit_cols[0]
    assert width == pytest.approx(4 * 600 * 0.1 - 100 * 0.1, rel=0.1)  # metrics model: em = 100 px at size 120
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_textpreview.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.textpreview'`

- [ ] **Step 4: Implement `editz/textpreview.py`**

Create `editz/textpreview.py`:

```python
"""text-preview: hook / caption / CTA text on a still, rendered through ASS + libass exactly as compose will.

For each text item: wrap and place it inside the selected platforms' safe area (ass.layout), sample the
still behind its box, pick light or dark text and the style (contrast.pick; `auto` adds a box only when the
contrast ratio is below [text] min_contrast), then write one .ass and render it with an ffmpeg that has libass.
`render=False` skips the libass step (layout, contrast and the .ass file only).
"""
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from editz import ass
from editz.config import Config, SafeZone
from editz.contrast import pick
from editz.fonts import FontFamily, font_path, pick_file
from editz.grade import cover_filter
from editz.platforms import SafeRect, safe_rect
from editz.raster import BytesRunner, chain, ffmpeg_argv, filter_path, read_rgb, render_to, run_bytes

FFMPEG_FULL = Path("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg")  # Homebrew's keg-only build with libass
RENDER_AT = 1.0  # seconds into the events: after every entry animation has finished
LIBASS_HINT = ("text rendering needs an ffmpeg built with libass (the `ass` filter); Homebrew's `ffmpeg` has none. "
               "Install the keg-only `brew install ffmpeg-full` (editz looks for "
               f"{FFMPEG_FULL}) or set [text] ffmpeg in config.toml")
WEIGHTS = {"hook": 700, "caption": 600, "cta": 700}


class TextError(Exception):
    pass


def has_ass_filter(binary: str, run: BytesRunner = run_bytes) -> bool:
    code, out, _ = run([binary, "-hide_banner", "-filters"], 30, None)
    return code == 0 and re.search(rb"^\s*\S+\s+ass\s", out, re.M) is not None


def libass_ffmpeg(configured: Path | None, run: BytesRunner = run_bytes,
                  is_file: Callable[[Path], bool] = Path.is_file) -> str:
    """The ffmpeg to render text with: [text] ffmpeg, else ffmpeg-full if installed, else ffmpeg on PATH."""
    if configured is not None:
        candidates = [str(configured.expanduser())]
    else:
        candidates = ([str(FFMPEG_FULL)] if is_file(FFMPEG_FULL) else []) + ["ffmpeg"]
    for c in candidates:
        if has_ass_filter(c, run):
            return c
    raise TextError(f"{LIBASS_HINT} (tried: {', '.join(candidates)})")


@dataclass(frozen=True)
class TextSpec:
    role: ass.Role
    text: str
    family: FontFamily
    size: int | None = None
    position: ass.Position = "middle"
    align: ass.Align = "center"
    preset: ass.Preset | Literal["auto"] = "auto"
    animation: ass.Animation = "none"
    weight: int | None = None


def safe_zone_filter(rect: SafeRect, width: int, height: int) -> str:
    """Tint everything outside the safe rect and outline the rect (drawbox works in any ffmpeg build)."""
    bands = [(0, 0, width, rect.y0), (0, rect.y1, width, height - rect.y1),
             (0, rect.y0, rect.x0, rect.height), (rect.x1, rect.y0, width - rect.x1, rect.height)]
    parts = [f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red@0.35:t=fill" for x, y, w, h in bands if w > 0 and h > 0]
    parts.append(f"drawbox=x={rect.x0}:y={rect.y0}:w={rect.width}:h={rect.height}:color=yellow@0.9:t=3")
    return ",".join(parts)


def build(specs: list[TextSpec], frame_rgb, rect: SafeRect, frame: tuple[int, int], fonts_root: Path,
          min_contrast: float, duration: float = 10.0) -> tuple[str, list[dict], list[Path]]:
    """(ass document, per-item report, font files used) for the specs on this frame."""
    height = frame[1]
    styles: dict[str, tuple[str, float, bool, ass.TextStyle]] = {}
    events: list[ass.Event] = []
    report: list[dict] = []
    fonts: list[Path] = []
    for i, spec in enumerate(specs):
        size = spec.size or ass.default_size(spec.role, height)
        floor = ass.min_size(spec.role, height)
        if size < floor:
            raise TextError(f"{spec.role} text must be at least {floor} px at this frame height (got {size})")
        file = pick_file(spec.family, spec.weight or WEIGHTS[spec.role])
        path = font_path(fonts_root, file.path)
        if not path.is_file():
            raise TextError(f"font file missing: {path} (run `editz fonts sync`)")
        metrics = ass.load_metrics(path)
        # place with the thicker of the two styles first, so the sampled region covers what will be drawn
        probe = ass.style_for("box" if spec.preset == "auto" else spec.preset, size, "#FFFFFF", "#000000")
        laid = ass.layout(metrics, spec.text, size, probe, rect, frame, spec.position, spec.align)
        x0, y0, x1, y1 = (max(0, int(v)) for v in laid.box)
        region = frame_rgb[y0:max(y0 + 1, y1), x0:max(x0 + 1, x1)]
        forced = None if spec.preset == "auto" else spec.preset == "box"
        choice = pick(region, min_contrast, box=forced)
        preset = spec.preset if spec.preset != "auto" else ("box" if choice.box else "outline")
        style = ass.style_for(preset, size, choice.text, choice.outline)
        laid = ass.layout(metrics, spec.text, size, style, rect, frame, spec.position, spec.align)
        name = f"{spec.role}{i}"
        styles[name] = (file.ass_name, size, file.ass_bold, style)
        events.append(ass.Event(name, laid, 0.0, duration, spec.animation))
        fonts.append(path)
        missing = metrics.missing(spec.text)
        report.append({
            "role": spec.role, "text": spec.text, "lines": laid.lines, "family": spec.family.family,
            "font_file": file.path, "ass_fontname": file.ass_name, "bold": file.ass_bold, "weight": file.weight,
            "size": size, "min_size": floor, "style": preset, "box": list(laid.box), "inside_safe_zone": laid.inside,
            "overflow": laid.overflow, "contrast": choice.as_dict(),
            "contrast_ok": choice.contrast_ratio >= min_contrast,
            **({"missing_glyphs": missing} if missing else {}),
        })
    return ass.document(frame, styles, events), report, fonts


def render_cmd(binary: str, still: Path, out: Path, ass_file: Path, fonts_dir: Path, pre: str) -> list[str]:
    vf = chain(pre, f"setpts=PTS+{RENDER_AT}/TB",
               f"ass=filename={filter_path(ass_file)}:fontsdir={filter_path(fonts_dir)}", "format=rgb24")
    return ffmpeg_argv("-i", str(still), "-frames:v", "1", "-vf", vf, "-update", "1", str(out), binary=binary)


def text_preview(
    still: Path,
    out: Path,
    specs: list[TextSpec],
    cfg: Config,
    fonts_root: Path,
    zone: SafeZone,
    platforms: list[str],
    size: tuple[int, int] = (1080, 1920),
    show_safe_zone: bool = False,
    ass_out: Path | None = None,
    render: bool = True,
    run: BytesRunner = run_bytes,
) -> dict:
    if not specs:
        raise TextError("nothing to render: give --hook, --caption and/or --cta")
    w, h = size
    rect = safe_rect(zone, w, h)
    frame_rgb = read_rgb(still, w, h, run=run, pre=cover_filter(w, h))
    doc, items, fonts = build(specs, frame_rgb, rect, size, fonts_root, cfg.text.min_contrast)
    if ass_out is not None:
        ass_out.parent.mkdir(parents=True, exist_ok=True)
        ass_out.write_text(doc)
    report = {"out": str(out) if render else None, "ass": str(ass_out) if ass_out else None, "size": [w, h],
              "platforms": platforms, "safe_zone": zone.model_dump(),
              "safe_rect": [rect.x0, rect.y0, rect.x1, rect.y1], "items": items}
    if not render:
        return report
    binary = libass_ffmpeg(cfg.text.ffmpeg, run)
    pre = chain(cover_filter(w, h), safe_zone_filter(rect, w, h) if show_safe_zone else "")
    with tempfile.TemporaryDirectory(prefix="editz-text-") as tmp:
        ass_file = Path(tmp) / "text.ass"
        ass_file.write_text(doc)
        fonts_dir = Path(tmp) / "fonts"
        fonts_dir.mkdir()
        for i, f in enumerate(dict.fromkeys(fonts)):  # only the fonts this preview uses
            os.symlink(f, fonts_dir / f"f{i}{f.suffix.lower()}")
        render_to(out, lambda t: render_cmd(binary, still, t, ass_file, fonts_dir, pre), run)
    report["renderer"] = binary if os.path.isabs(binary) else (shutil.which(binary) or binary)
    return report
```

- [ ] **Step 5: Run the tests**

(The skip is the libass test on a machine without ffmpeg-full.)

Run: `uv run pytest tests/test_textpreview.py -q`
Expected: PASS (`7 passed, 1 skipped`)

- [ ] **Step 6: Commit**

```bash
git add editz/textpreview.py tests/test_textpreview.py
git commit -m "feat: text-preview with contrast-picked styles rendered via libass"
```

---

### Task 14: `editz fonts sync|add|list`, `editz text-preview`, doctor checks

**Files:**
- Modify: `editz/cli.py` (imports, `doctor`, new commands appended)
- Modify: `editz/doctor.py` (imports; `text_checks` appended)
- Test: `tests/test_cli_text.py`

- [ ] **Step 1: Decisions**

- `fonts sync [--force]`, `fonts add FILE --tags a,b --role display [--role body] [--family NAME]`, `fonts list [--json]`.
- `text-preview STILL --font "<display>[,<body>]"` with `--hook`, `--caption`, `--cta` (hook and CTA use the display font, the caption the body font), `--style auto|outline|shadow|box`, `--hook-size`, `--caption-size`, `--hook-position`/`--caption-position`/`--cta-position` (`top|middle|bottom|x,y`; defaults middle, bottom, `0.5,0.65`), `--align`, `--uppercase-hook`, `--platforms a,b` or `--platform x`, `--show-safe-zone`, `--size`, `--ass-out`, `--no-render`. Prints the JSON report.
- `editz doctor` gains two checks: "ffmpeg with libass" (FAIL with the install hint when missing — compose needs it) and "font library" (FAIL until `editz fonts sync`).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_cli_text.py`:

```python
import json
from pathlib import Path

import pytest
from fontfix import make_font
from images import needs_ffmpeg, split
from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz.cli import app
from editz.config import Config
from editz.doctor import text_checks
from editz.fonts import SyncReport

runner = CliRunner()


def _fonts() -> Path:
    return config_mod.REPO_ROOT / "fonts"


def _add(tmp_path: Path, family: str, *args: str):
    font = make_font(tmp_path / f"{family}.ttf", family=family)
    return runner.invoke(app, ["fonts", "add", str(font), *args])


def test_fonts_add_and_list(tmp_path: Path):
    result = _add(tmp_path, "Brand Sans", "--tags", "bold,energetic", "--role", "display")
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "added Brand Sans (brand-sans): 1 file(s), tags [bold, energetic], roles [display]"
    assert (_fonts() / "user" / "brand-sans" / "Brand_Sans.ttf").is_file()
    listed = runner.invoke(app, ["fonts", "list"])
    assert "Brand Sans" in listed.output and "user-supplied" in listed.output
    data = json.loads(runner.invoke(app, ["fonts", "list", "--json"]).output)
    assert data["families"][0]["license"] == "user-supplied"
    bad = _add(tmp_path, "Other", "--tags", "spooky")
    assert bad.exit_code == 1 and "invalid --tags/--role: 'spooky'" in bad.output


def test_fonts_list_empty():
    assert "run `editz fonts sync`" in runner.invoke(app, ["fonts", "list"]).output


def test_fonts_sync_cli(monkeypatch):
    seen = {}

    def fake_sync(root, force=False):
        seen["root"], seen["force"] = root, force
        return SyncReport(installed=["anton"], unchanged=["inter"])

    monkeypatch.setattr(cli, "sync_fonts", fake_sync)
    result = runner.invoke(app, ["fonts", "sync", "--force"])
    assert result.exit_code == 0, result.output
    assert "  + anton" in result.output and "1 installed, 1 already up to date (google/fonts @ 47d54ca1ebb1)" in result.output
    assert seen == {"root": _fonts(), "force": True}


@needs_ffmpeg
def test_text_preview_no_render(tmp_path: Path):
    _add(tmp_path, "Hook Face", "--role", "display")
    _add(tmp_path, "Body Face", "--role", "body")
    still = split(tmp_path / "s.png", "white", "black", 216, 384)
    result = runner.invoke(app, ["text-preview", str(still), "--font", "Hook Face,Body Face", "--hook", "go now",
                                 "--uppercase-hook", "--hook-position", "top", "--caption", "the trail",
                                 "--size", "216x384", "--platform", "tiktok", "--no-render",
                                 "--ass-out", str(tmp_path / "t.ass")])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["platforms"] == ["tiktok"] and report["out"] is None
    hook, cap = report["items"]
    assert (hook["text"], hook["family"], hook["contrast"]["text"]) == ("GO NOW", "Hook Face", "#101010")
    assert (cap["family"], cap["contrast"]["text"]) == ("Body Face", "#FFFFFF")
    assert (tmp_path / "t.ass").read_text().startswith("[Script Info]")


@pytest.mark.parametrize(("args", "message"), [
    (["--font", "Nope", "--hook", "x"], "no font family 'Nope'"),
    (["--font", "Hook Face", "--hook", "x", "--platform", "snapchat"], "unknown platform"),
    (["--font", "Hook Face"], "nothing to render"),
])
@needs_ffmpeg
def test_text_preview_errors(tmp_path: Path, args, message):
    _add(tmp_path, "Hook Face", "--role", "display")
    still = split(tmp_path / "s.png", "white", "black")
    result = runner.invoke(app, ["text-preview", str(still), "--no-render", *args])
    assert result.exit_code == 1 and message in result.output


def test_text_preview_bad_position(tmp_path: Path):
    _add(tmp_path, "Hook Face", "--role", "display")
    result = runner.invoke(app, ["text-preview", "s.png", "--font", "Hook Face", "--hook", "x",
                                 "--hook-position", "2,2"])
    assert result.exit_code == 2 and "fractions" in result.output


def test_doctor_text_checks(tmp_path: Path):
    def run(cmd, timeout, stdin):
        return 0, b" T.C ass  V->V  Render ASS subtitles\n", ""

    checks = text_checks(Config(), run=run, is_file=lambda p: False)
    assert [(c.name, c.ok) for c in checks] == [("ffmpeg with libass", True), ("font library", False)]
    assert "editz fonts sync" in checks[1].detail
    none = text_checks(Config(), run=lambda cmd, t, i: (0, b"", ""), is_file=lambda p: False)
    assert not none[0].ok and "brew install ffmpeg-full" in none[0].detail
```

- [ ] **Step 3: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_text.py -q`
Expected: FAIL with `ImportError: cannot import name 'text_checks' from 'editz.doctor'`

- [ ] **Step 4: Doctor checks**

In `editz/doctor.py`, replace the import block (everything above `Runner = …`):

```python
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from editz.config import SdkConfig
from editz.runtime import build_run_cmd
from editz.sdkrun import json_lines
```

with:

```python
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from editz.config import Config, SdkConfig, fonts_root
from editz.fonts import FontError, load_catalog
from editz.raster import BytesRunner, run_bytes
from editz.runtime import build_run_cmd
from editz.sdkrun import json_lines
from editz.textpreview import TextError, libass_ffmpeg
```

Append to the end of `editz/doctor.py`:

```python
def text_checks(
    cfg: Config,
    run: BytesRunner = run_bytes,
    is_file: Callable[[Path], bool] = Path.is_file,
) -> list[Check]:
    """Plan 2c: an ffmpeg with libass for text, and the font library."""
    try:
        binary = libass_ffmpeg(cfg.text.ffmpeg, run, is_file)
        checks = [Check("ffmpeg with libass", True, binary)]
    except TextError as e:
        checks = [Check("ffmpeg with libass", False, str(e))]
    try:
        catalog = load_catalog(fonts_root(cfg))
        n = len(catalog.families)
        checks.append(Check("font library", n > 0, f"{n} families" if n else "empty: run `editz fonts sync`"))
    except FontError as e:
        checks.append(Check("font library", False, str(e)))
    return checks
```

- [ ] **Step 5: CLI**

In `editz/cli.py`, replace the import block again (it now also imports fonts, platforms and textpreview):

```python
import json
import re
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.config import Config, SdkConfig, find_config_path, load_config, luts_root, projects_root
from editz.doctor import run_checks
from editz.grade import AppliedLook, GradeError, grade, grade_preview, stitched_still, thumbnail
from editz.import_stitched import import_stitched
from editz.library import LibraryError, bake_look, cube_path, entry_paths, list_entries, load_entry
from editz.looks import Look, colour_filter, look_seed
from editz.lut import bake_table, cube_text
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project, relink as relink_sources
from editz.raster import RasterError
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
from editz.stitch import ColorParams, StitchError, StitchJob, parse_jobs, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
```

with:

```python
import json
import re
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.config import Config, SdkConfig, find_config_path, fonts_root, load_config, luts_root, projects_root
from editz.doctor import run_checks, text_checks
from editz.fonts import GOOGLE_FONTS_COMMIT, FontError, add_font, find_family, load_catalog, sync_fonts
from editz.grade import AppliedLook, GradeError, grade, grade_preview, stitched_still, thumbnail
from editz.import_stitched import import_stitched
from editz.library import LibraryError, bake_look, cube_path, entry_paths, list_entries, load_entry
from editz.looks import Look, colour_filter, look_seed
from editz.lut import bake_table, cube_text
from editz.platforms import PlatformError, safe_zone_for, select_platforms
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project, relink as relink_sources
from editz.raster import RasterError
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
from editz.stitch import ColorParams, StitchError, StitchJob, parse_jobs, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
from editz.textpreview import TextError, TextSpec, text_preview
```

In `doctor()` in `editz/cli.py`, replace:

```python
    checks = run_checks(cfg.sdk)
    for c in checks:
```

with:

```python
    checks = run_checks(cfg.sdk) + text_checks(cfg)
    for c in checks:
```

Append to the end of `editz/cli.py`:

```python
# ---- Fonts and text previews (Plan 2c) ---------------------------------------------------------------------

fonts_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(fonts_app, name="fonts", help="The font library: sync the curated OFL set, add your own, list.")


def _split_csv(values: list[str] | None) -> list[str]:
    return [v.strip() for item in values or [] for v in item.split(",") if v.strip()]


@fonts_app.command("sync")
def fonts_sync(force: Annotated[bool, typer.Option("--force", help="Re-download even if installed.")] = False) -> None:
    """Download the curated Google Fonts set (pinned commit, sha256-checked) into fonts/."""
    cfg, _ = _load_config()
    root = fonts_root(cfg)
    try:
        report = sync_fonts(root, force=force)
    except FontError as e:
        raise _fail(str(e)) from e
    for fid in report.installed:
        typer.echo(f"  + {fid}")
    typer.echo(f"{root}: {len(report.installed)} installed, {len(report.unchanged)} already up to date "
               f"(google/fonts @ {GOOGLE_FONTS_COMMIT[:12]})")


@fonts_app.command("add")
def fonts_add(
    file: Annotated[Path, typer.Argument(help="A .ttf or .otf file.")],
    tags: Annotated[list[str] | None, typer.Option("--tags", help="Moods, comma-separated: bold, energetic, "
                                                   "elegant, calm, playful, adventurous, minimal.")] = None,
    role: Annotated[list[str] | None, typer.Option("--role", help="display and/or body (repeatable).")] = None,
    family: Annotated[str | None, typer.Option("--family", help="Family name (default: from the font).")] = None,
) -> None:
    """Add your own font to fonts/fonts.json (licence recorded as user-supplied)."""
    cfg, _ = _load_config()
    try:
        fam = add_font(fonts_root(cfg), file, _split_csv(tags), _split_csv(role), family)
    except FontError as e:
        raise _fail(str(e)) from e
    typer.echo(f"added {fam.family} ({fam.id}): {len(fam.files)} file(s), tags [{', '.join(fam.tags)}], "
               f"roles [{', '.join(fam.roles)}]")


@fonts_app.command("list")
def fonts_list(as_json: Annotated[bool, typer.Option("--json", help="Print the catalog as JSON.")] = False) -> None:
    """List the font catalog."""
    cfg, _ = _load_config()
    try:
        catalog = load_catalog(fonts_root(cfg))
    except FontError as e:
        raise _fail(str(e)) from e
    if as_json:
        typer.echo(json.dumps(catalog.model_dump(mode="json")))
        return
    if not catalog.families:
        typer.echo("no fonts yet: run `editz fonts sync`")
    for fam in catalog.families:
        weights = ",".join(str(f.weight) for f in fam.files)
        typer.echo(f"{fam.family:<20} {'/'.join(fam.roles):<13} [{', '.join(fam.tags)}]  {weights}  {fam.license}")


def _parse_position(text: str) -> str | tuple[float, float]:
    if text in ("top", "middle", "bottom"):
        return text
    try:
        x, y = (float(v) for v in text.split(","))
    except ValueError as e:
        raise typer.BadParameter(f"position is top, middle, bottom or x,y fractions (got {text!r})") from e
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise typer.BadParameter("x,y positions are fractions of the frame (0..1)")
    return x, y


@app.command("text-preview")
def text_preview_cmd(
    still: Annotated[Path, typer.Argument(help="Still image (any size: it is scaled to cover --size).")],
    font: Annotated[str, typer.Option("--font", help='"<display>[,<body>]" font families.')],
    out: Annotated[Path, typer.Option("--out", help="PNG to write.")] = Path("text-preview.png"),
    hook: Annotated[str | None, typer.Option("--hook", help="Hook text (display font).")] = None,
    caption: Annotated[str | None, typer.Option("--caption", help="Caption text (body font).")] = None,
    cta: Annotated[str | None, typer.Option("--cta", help="Call-to-action text (display font).")] = None,
    style: Annotated[Literal["auto", "outline", "shadow", "box"],
                     typer.Option("--style", help="auto adds a box only when contrast is too low.")] = "auto",
    hook_size: Annotated[int | None, typer.Option("--hook-size", help="px (min 72 at 1920 tall).")] = None,
    caption_size: Annotated[int | None, typer.Option("--caption-size", help="px (min 48 at 1920 tall).")] = None,
    hook_position: Annotated[str, typer.Option("--hook-position", help="top|middle|bottom|x,y")] = "middle",
    caption_position: Annotated[str, typer.Option("--caption-position", help="top|middle|bottom|x,y")] = "bottom",
    cta_position: Annotated[str, typer.Option("--cta-position", help="top|middle|bottom|x,y")] = "0.5,0.65",
    align: Annotated[Literal["left", "center", "right"], typer.Option("--align")] = "center",
    uppercase_hook: Annotated[bool, typer.Option("--uppercase-hook", help="Upper-case the hook.")] = False,
    platforms: Annotated[str | None, typer.Option("--platforms", help="Comma list (default: all).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Use only this platform's zone.")] = None,
    show_safe_zone: Annotated[bool, typer.Option("--show-safe-zone", help="Tint the unsafe margins.")] = False,
    size: Annotated[str, typer.Option("--size", help="Frame WxH.")] = "1080x1920",
    ass_out: Annotated[Path | None, typer.Option("--ass-out", help="Also save the .ass file here.")] = None,
    no_render: Annotated[bool, typer.Option("--no-render", help="Layout + contrast + .ass only (no libass).")] = False,
) -> None:
    """Render hook/caption/CTA text on a still with a font pair (ASS via libass, as compose does); JSON report."""
    cfg, _ = _load_config()
    try:
        names = select_platforms(cfg, platforms, platform)
        zone = safe_zone_for(cfg, names)
        catalog = load_catalog(fonts_root(cfg))
        display_name, _, body_name = font.partition(",")
        display = find_family(catalog, display_name)
        body = find_family(catalog, body_name) if body_name.strip() else display
    except (PlatformError, FontError) as e:
        raise _fail(str(e)) from e
    specs = []
    if hook:
        specs.append(TextSpec("hook", hook.upper() if uppercase_hook else hook, display, hook_size,
                              _parse_position(hook_position), align, style))
    if caption:
        specs.append(TextSpec("caption", caption, body, caption_size, _parse_position(caption_position), align,
                              style))
    if cta:
        specs.append(TextSpec("cta", cta, display, None, _parse_position(cta_position), align, style))
    try:
        report = text_preview(still, out, specs, cfg, fonts_root(cfg), zone, names, size=_parse_size(size),
                              show_safe_zone=show_safe_zone, ass_out=ass_out, render=not no_render)
    except (TextError, FontError, RasterError) as e:
        raise _fail(str(e)) from e
    typer.echo(json.dumps(report))
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_cli_text.py -q`
Expected: PASS (`9 passed`)

- [ ] **Step 7: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`378 passed, 12 skipped`)

- [ ] **Step 8: Commit**

```bash
git add editz/cli.py editz/doctor.py tests/test_cli_text.py
git commit -m "feat: editz fonts sync/add/list, text-preview, doctor checks libass and fonts"
```

---

### Task 15: Documentation, config.toml, end-to-end check

**Files:**
- Modify: `config.toml`, `README.md`

- [ ] **Step 1: config.toml**

In `config.toml`, append after the `# projects_dir = …` line (the end of the file):

```toml
# luts_dir = "luts"          # look library (<name>.cube + <name>.json); default: <repo>/luts
# fonts_dir = "fonts"        # font library (fonts.json + files); default: <repo>/fonts

[looks]
# dedupe_threshold = 1.0     # mean |LUT difference| (0-255 units) under which bake-lut reuses an existing look
# reference_still = "docs/assets/reference.jpg"   # thumbnail background; default: a synthetic reference card

[text]
# ffmpeg = "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg"  # an ffmpeg with libass; default: ffmpeg-full if installed, else PATH
# min_contrast = 4.5         # WCAG-style ratio under which `--style auto` puts text on a box

# Safe zones: margins (fractions of the 1080x1920 frame) covered by each app's UI. Text stays inside the
# intersection of the selected platforms (default all three: top 0.14, bottom 0.22, left 0.06, right 0.15).
# Change a single key to follow an app update; other keys and platforms keep their defaults.
# [platforms.reels.safe_zone]
# top = 0.12
# bottom = 0.20
# left = 0.05
# right = 0.12
# [platforms.shorts.safe_zone]
# top = 0.12
# bottom = 0.20
# left = 0.05
# right = 0.15
# [platforms.tiktok.safe_zone]
# top = 0.14
# bottom = 0.22
# left = 0.06
# right = 0.15
```

- [ ] **Step 2: README**

In `README.md` make these four replacements.

In `README.md`, replace:

```markdown
- [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it), ffmpeg
```

with:

```markdown
- [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it), ffmpeg
- For text (`text-preview`, later `compose`): an ffmpeg with libass. Homebrew's `ffmpeg` has none; `brew install ffmpeg-full` adds a keg-only build that editz finds by itself (or set `[text] ffmpeg`)
```

In `README.md`, replace:

```markdown
Measure stitch speed on your machine:
```

with:

````markdown
Looks, fonts and text:

```bash
uv run editz bake-lut look.json                      # colour params -> luts/<name>.cube + .json (+ thumbnail)
uv run editz looks                                   # the LUT library; `editz looks thumb <name>` re-renders one
uv run editz grade-preview still.jpg --look warm-film --out p.png        # agent tool (prints JSON)
uv run editz grade clip.mp4 --look warm-film --out graded.mp4             # LUT + grain + vignette
uv run editz fonts sync                              # curated Google Fonts set -> fonts/ (pinned, sha256-checked)
uv run editz fonts add MyFont.ttf --tags bold,playful --role display
uv run editz text-preview still.jpg --font "Anton,Inter" --hook "Into the clouds" --caption "Day 3" --show-safe-zone --out t.png
```

Measure stitch speed on your machine:
````

In `README.md`, replace:

````markdown
uv run pytest           # unit tests; no container or footage needed
```
````

with:

````markdown
uv run pytest           # unit tests; no container or footage needed
EDITZ_NETWORK_TESTS=1 uv run pytest -m network   # real `fonts sync` from GitHub (~1 min)
```
````

In `README.md`, replace:

```markdown
| 2c | Looks and `.cube` LUT library, font library, text previews | planned |
```

with:

```markdown
| 2c | Looks and `.cube` LUT library, font library, text previews | ✅ done |
```

- [ ] **Step 3: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`378 passed, 12 skipped`)

- [ ] **Step 4: Check**

The repo's config.toml still parses:

Run: `uv run python -c "from editz.config import load_config; from pathlib import Path; print(load_config(Path('config.toml')).platforms['tiktok'].safe_zone)"`
Expected output: `top=0.14 bottom=0.22 left=0.06 right=0.15`

- [ ] **Step 5: End-to-end on synthetic media (manual)**

Run in a scratch folder (`E=$(mktemp -d)`), with the libraries pointed there so the repo's `luts/` and `fonts/` stay untouched:

```bash
E=$(mktemp -d)
printf '[paths]\nluts_dir = "%s/luts"\nfonts_dir = "%s/fonts"\n' $E $E > $E/config.toml
export EDITZ_CONFIG=$E/config.toml
cat > $E/warm.json <<'EOF'
{"name": "warm-film", "tags": ["warm", "film", "golden-hour"],
 "colour": {"eq": {"contrast": 1.08, "saturation": 1.12, "gamma": 0.97},
            "colorbalance": {"highlights": {"r": 0.06, "b": -0.04}, "shadows": {"b": 0.03}},
            "curves": {"master": [[0, 0.03], [0.5, 0.52], [1, 0.97]]}},
 "finish": {"grain": 8, "vignette": 0.35}}
EOF
ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc2=s=1920x960 -frames:v 1 $E/eq.png
ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc2=s=640x360:d=2:r=30 -pix_fmt yuv420p $E/clip.mp4
uv run editz bake-lut $E/warm.json
uv run editz looks
uv run editz grade-preview $E/eq.png --view 30,-10,90 --size 540x960 --look warm-film --out $E/prev.png
uv run editz grade $E/clip.mp4 --look warm-film --out $E/graded.mp4
uv run editz fonts sync
uv run editz text-preview $E/prev.png --font "Anton,Inter" --hook "Into the clouds" --uppercase-hook \
  --caption "Day 3 on the ridge" --no-render
```

Expected (checked while writing this plan): `baked warm-film: …/luts/warm-film.cube`; `looks` lists `warm-film  <date>  [warm, film, golden-hour]  …/warm-film.thumb.png`; `grade-preview` prints JSON whose `filter` starts `v360=e:flat:yaw=30:pitch=-10:h_fov=90:v_fov=121.2845:w=540:h=960,lut3d=file=…`; `grade` prints JSON with `"look": "warm-film"`; `fonts sync` ends `18 installed, 0 already up to date (google/fonts @ 47d54ca1ebb1)` (run it again: `0 installed, 18 already up to date`); `text-preview` reports the hook `"INTO THE CLOUDS"` in Anton at 96 px inside the safe zone, white text with a dark outline (contrast ratio ≈ 8.9 on that preview), `contrast_ok: true`. `head -5 $E/luts/warm-film.cube` shows `TITLE "warm-film"`, `LUT_3D_SIZE 33`, `DOMAIN_MIN 0.0 0.0 0.0`, `DOMAIN_MAX 1.0 1.0 1.0`, then the first `R G B` row.

- [ ] **Step 6: With libass (after `brew install ffmpeg-full`)**

Homebrew upgrades outdated shared dependencies when it installs a formula; to avoid touching the existing `ffmpeg`, use `HOMEBREW_NO_INSTALL_UPGRADE=1 brew install ffmpeg-full`. Then:

```bash
uv run pytest -m libass -v            # expect: 1 passed
uv run editz doctor                   # [ok  ] ffmpeg with libass  /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg
uv run editz text-preview $E/prev.png --font "Anton,Inter" --hook "Into the clouds" --caption "Day 3" \
  --show-safe-zone --out $E/text.png  # look at it: Anton hook mid-frame, Inter caption above the bottom margin
```

If the libass test fails on "fills the box", libass picked a fallback font: check the catalog's `ass_name` for that file against `fc-scan --format '%{family}\n' <file>` and report it — the matching rule in Task 10 would need changing. If it fails on width, adjust `ass.Metrics.em_px` to the measured scale.

- [ ] **Step 7: Commit**

```bash
git add config.toml README.md
git commit -m "docs: plan 2c commands, config keys and the libass requirement"
```

---

## Spec gaps and changes found while planning

1. **libass is not in Homebrew's ffmpeg.** The spec's compose ("ASS text via libass") and this plan's text-preview need `ffmpeg-full` (keg-only) or another libass build. The spec's requirements and `doctor` table should list it; this plan adds the doctor check and README line. Plan 2d must render text with `textpreview.libass_ffmpeg()`, not plain `ffmpeg`.
2. **Permanent Marker is Apache-2.0, not SIL OFL.** The spec calls the starting set "open-licence (SIL OFL)". Apache-2.0 also allows commercial use, so it stays, recorded as `Apache-2.0`; the spec wording should say "OFL or Apache-2.0".
3. **"Rendered through an identity HALD CLUT"**: no Hald level gives a 33-point cube, so the identity is an exact 33³ grid in Hald (red-fastest) order. Same idea, more accurate; the spec wording could say "identity CLUT".
4. **grade-preview's base colour is an approximation.** The spec says the Colorist previews "base and look settings applied"; MediaSDK's base params only exist inside the SDK at stitch time. Every report flags `base_approximation`. If the Colorist needs exact base colour, the fallback is a tiny 1-frame `stitch-frames` job (slow, container).
5. **Vignette has no separate strength in ffmpeg** (only the lens angle), so a look's vignette is one number, the angle (0–π/2).
6. **Safe zones are estimates.** None of the platforms publishes organic margins; the defaults reproduce the spec's intersection and add a 6% left margin the spec doesn't mention.
7. **Near-duplicate = colour and finish.** The spec says a near-duplicate reuses the entry; this plan also requires matching grain/vignette, since two looks with the same LUT but different grain are different looks.
8. **Font roles** are `display` / `body` (the spec says "hook/display or caption/body"); mood tags for the 18 families are this plan's choice (in `CURATED`), editable in `fonts.json` and by `fonts add`.
9. **Italic and thin weights aren't synced** (Montserrat/Inter/Playfair italics, Poppins Thin–Light). Easy to add to `CURATED` if a style needs them.
10. **Grain seeds** derive from the look name; per-reel variation (`look_seed(name, salt=reel)`) is left to Plan 2d/3, which know the reel.

## Self-Review

**Spec coverage** (the brief's items and the spec's "Looks and the LUT library", "Text and fonts", "Target platforms"):

| Requirement | Task |
| --- | --- |
| Look model: eq / colorbalance / curves (preset or points) / hue + grain + vignette + metadata, validation ranges | 3 |
| bake-lut: identity CLUT → 33³ Adobe .cube (TITLE, LUT_3D_SIZE, DOMAIN_MIN/MAX, R fastest), round-trip verified | 4, 7 |
| `luts/<name>.cube` + `.json`, `[paths] luts_dir` (default `<repo>/luts`, gitignored), names unique, near-duplicate reuse | 1, 5, 7 |
| `editz looks` list (name, tags, created, thumbnail); `looks thumb <name>` on a reference still | 6, 7 |
| grade-preview: stitched frame or any image, optional flat View, base colour approximation (labelled), look → PNG, agent tool (JSON) | 3, 6, 7 |
| grade: lut3d + noise grain + vignette on video / image / frame sequence, deterministic seeds | 3, 6, 7 |
| fonts sync: curated 18 families from google/fonts, pinned SHA, per-file sha256, variable vs static resolved, fonts.json (family, files/weights, moods, roles, licence, copyright) | 10, 11, 14 |
| fonts add: TTF/OTF validated with fontTools, licence `user-supplied`, tags/roles | 10, 14 |
| text-preview: font pair, style presets (outline / shadow / box), contrast-picked colour with WCAG ratio reported, sizes hook ≥ 72 / captions ≥ 48 at 1080×1920 | 9, 12, 13, 14 |
| ASS/libass chosen for preview == final; ffmpeg libass checked | 12, 13, 14 |
| `--show-safe-zone`; `[platforms.<name>.safe_zone]` config models with reels/shorts/tiktok defaults and their intersection; `--platform` | 1, 8, 13, 14 |
| Tests: synthetic ffmpeg images, LUT round trip, ASS structure goldens, contrast unit tests, fake TTFs via fontTools, mocked downloads, opt-in real sync (`EDITZ_NETWORK_TESTS=1`) | 2–14 |
| 2a safety patterns: atomic writes, staged publish (no partial pairs), name sanitising / path containment | 2, 5, 6, 10, 11 |
| Generic short-form (Reels, Shorts, TikTok), nothing Instagram-specific | 1, 8 (every platform is config) |

**Placeholder scan:** every code step has the complete file or the exact block to replace/append; every run step has its command and the output the replay produced. No "TBD", "similar to", or undefined names.

**Type and name consistency:** checked by the replay (each task imports only what earlier tasks define): `AppliedLook(name, cube, finish, seed)` and `look_filter` (Task 6) are what the CLI (7) builds; `cover_filter` (6) is reused by `textpreview` (13); `SafeZone`/`PlatformConfig` (1) feed `select_platforms`/`safe_zone_for`/`safe_rect` (8), used by `ass.layout` (12) and `text_preview` (13); `FontFamily`, `pick_file`, `font_path` (10) are what `textpreview.build` uses; `sync_fonts`, `SyncReport`, `GOOGLE_FONTS_COMMIT` (11) are what `fonts sync` (14) imports; `libass_ffmpeg`/`TextError` (13) are what `doctor.text_checks` (14) uses. The text-style dataclass is `ass.TextStyle`, distinct from the colour `looks.Look`.
