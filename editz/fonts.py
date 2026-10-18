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
