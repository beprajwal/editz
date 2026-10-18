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
import fcntl
import hashlib
import io
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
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


@contextmanager
def catalog_lock(root: Path) -> Iterator[None]:
    """Exclusive lock for every read-modify-write of fonts.json (fonts add, fonts sync)."""
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".catalog.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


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
    for label, value in (("family", family), ("subfamily", sub), ("typographic family", names.getDebugName(16) or "")):
        if re.search(r"[,\x00-\x1f\x7f]", value):
            raise FontError(f"unsafe {label} name {value!r}: font names must not contain commas or control "
                            "characters (they would corrupt the ASS file)")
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


def instantiate(data: bytes, family: str, weight: int, opsz: float | None = None) -> bytes:
    """A static instance of a variable font at `weight`, deterministically. Other axes stay at their defaults,
    except `opsz` (optical size) when given and the font has that axis: it is clamped into the axis range."""
    font = _open(data)
    if "fvar" not in font:
        raise FontError(f"{family}: not a variable font")
    axes = {a.axisTag: a for a in font["fvar"].axes}
    if "wght" not in axes or not axes["wght"].minValue <= weight <= axes["wght"].maxValue:
        raise FontError(f"{family}: weight {weight} is outside the font's wght axis")
    location = {tag: (weight if tag == "wght" else a.defaultValue) for tag, a in axes.items()}
    if opsz is not None and "opsz" in axes:
        location["opsz"] = min(max(opsz, axes["opsz"].minValue), axes["opsz"].maxValue)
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
    with catalog_lock(root):
        return _add_font_locked(root, file, data, info, fam_id, fam_name, moods)


def _add_font_locked(root: Path, file: Path, data: bytes, info: dict, fam_id: str, fam_name: str,
                     moods: FontFamily) -> FontFamily:
    catalog = load_catalog(root)
    existing = next((f for f in catalog.families if f.id == fam_id), None)
    if existing is not None and existing.source != "user":  # checked before anything is written
        raise FontError(f"{fam_name!r} is a synced Google Fonts family; pass --family to add it under another name")
    base = root.resolve()
    src = file.resolve()
    if base in src.parents:
        rel = src.relative_to(base).as_posix()
    else:
        rel = f"user/{fam_id}/{_safe_filename(file.name)}"
        _write(base / rel, data)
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
    meta_sha256: str = ""  # of METADATA.pb at the pinned commit ("" = not verified; only fakes in tests)
    license_sha256: str = ""  # of the licence text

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


_DOC_SHA = {
    "bebas-neue": ("180da4f2ee7757e589eb5cb82f32c58b64c49f015e504ccab6b21401e7f5d43a", "72082f6cb4d04be2ecf7cc7d9e1e7d73787f0af8a5a278a47cade70c16b78341"),
    "anton": ("53e7d98a610693d7163915083540a2400f2663ec775753230d15861087c116e1", "ee67e6ee22790b7929f1a3769ca2801d565c64b5a9096942c1adf5596de9c9e4"),
    "archivo-black": ("def0eb81b3f0d8739a25566ce484cac9e396ad46108a02a809dd8a04c26bfdc5", "3173acd82f8c6159b5b1037b539fcbd4edff68e65c2ea8b9412b5a5ca97b08ff"),
    "oswald": ("3d5119d2e99a15e7c2973937d10a77e7aa1fc6a28fe173b02e059485aa596097", "0fd731a904b729a4e02eaf5e8ebd06783edd9abe400e8882760160230675b652"),
    "bungee": ("ec1a73318ff76d666c2e3cad5948b6799f4a9ed6d6af59e787f4e5372c291edf", "d5787a50dde5be6c6daecab9ed459939b1bc37cff0d0e00257eaf1ec2cf4c16c"),
    "montserrat": ("c48dbcaee013b8f6a33e7e6a79191adbf098a36839367d9750598594ff664e5f", "8b7141c03fa4f8d44e6345d5d4931709290f0f67875e452e95ac1fd3a027802e"),
    "poppins": ("8121646e47a90cbcd2f4664e0df036944880035522b4f25ec51cb9465428b346", "6be04893d770899a015649c7aa3b582f871b272f8747a92b78b17c3e5c8b2573"),
    "inter": ("79e4721ef4f72251c6080a40dfd9efb6728b4df1fc690f0c70eb4b1b5303a5b0", "5b9321a4298cfeb6b34354164a1c3afc3db114569984c502b9b35d988fd58c57"),
    "space-grotesk": ("3713adf5c1a21affdbede103b6bb23f551d4195771fa8bc1b91ce813bd1623ee", "564ce565c371c5e5bbf286006565a7c9aa55a9f56e7ca58d56e05d649dd61a72"),
    "syne": ("ed8e42eac65f684ca698aaa4f918b3985c932a7a12d57e55183184fe8dcaadb7", "cc43cdce6f91c57989af8459341c276655e34224e954fa69c2ad700831a742d8"),
    "playfair-display": ("c9e6a996754f710fb7ff2ba36f8dd807244318d561d63d247a22199ea1a5e94a", "566be814f8e96e93dfa16101331557eb6b5467e9e03f627c0910fe93ca12300e"),
    "dm-serif-display": ("3014380ddec81e774af2ab07a903542367573ce4e4d19ca8c01b928e970c1268", "a3e5cdd67d4571dd0a24fcc968de0efde7ae97ef752daf0906e4767619dd7231"),
    "abril-fatface": ("fb7807509c5cdceaa33c8748b4e387b14d37a70a24cdc7511101a6208fc86c19", "aba8997e16b1e3888c6e855ba883c70d96bd4375bff8cb9c7ce0f097200f74b8"),
    "caveat": ("038342ea08d3f09e11b7f08cfd1e1d556b4f56a48269b0909395aa6fecd4c4f7", "1f9d81d094273d82f3898a1ee8b598a717d050ecbf5ff7bede105b704880157b"),
    "permanent-marker": ("b599556f98f06e259fa85f6a774e036aa9eac3b8db6dc74f9288bf377b0f416e", "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    "pacifico": ("397f1aaefe8d0e372e23f4959a95498373a7b03b1e373f0799b2896499286ae5", "a47e5daeda73568969395c656823102678f2eefb0d7d7ecb47aac4cc17e42204"),
    "lobster": ("f4ec557428a890a5256da9da2aa484a18ac861b36096f09be123eaf6cf0af99e", "88aece7d90f2bb7049719f11619a560af22af3451af141f12aa4f46bb157a99b"),
    "righteous": ("bff2ea4eb25ab6a2b5f9f00ef0109c1d20f75827233420e97c45b95f54fe9b6a", "1c5bc055869d5e9151ec7774082727db720ec4293c65be67f91a4bdcaeb02998"),
}
CURATED = tuple(replace(c, meta_sha256=_DOC_SHA[c.id][0], license_sha256=_DOC_SHA[c.id][1]) for c in CURATED)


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


ALLOWED_HOSTS = ("raw.githubusercontent.com",)
MAX_DOWNLOAD = 20 * 1024 * 1024  # bytes per file


def _check_url(url: str) -> None:
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname not in ALLOWED_HOSTS:
        raise FontError(f"refusing {url}: downloads are only allowed from https://{ALLOWED_HOSTS[0]}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirect)


def _open_url(req):
    return _opener.open(req, timeout=HTTP_TIMEOUT)


def http_get(url: str) -> bytes:
    _check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "editz-fonts-sync"})
    try:
        with _open_url(req) as r:
            data = r.read(MAX_DOWNLOAD + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FontError(f"download failed: {url}: {e}") from e
    if len(data) > MAX_DOWNLOAD:
        raise FontError(f"{url}: larger than {MAX_DOWNLOAD // 1024 // 1024} MB; refusing")
    return data


def _origin(cur: Curated, cf: CuratedFile) -> str:
    """Where a synced file came from, including how it was instanced: a change of weights or optical size
    changes this string, so `fonts sync` re-instances without --force."""
    base = f"{cur.folder}/{cf.name}@{cf.sha256}"
    if not cf.instances:
        return base
    return f"{base}#wght={','.join(str(w) for w in cf.instances)};opsz={'max' if 'display' in cur.roles else 'default'}"


def _family_ok(root: Path, fam: FontFamily | None, cur: Curated) -> bool:
    """Is this synced family already installed exactly as pinned (no download needed)?"""
    if fam is None or fam.source != "google-fonts":
        return False
    want = {_origin(cur, cf) for cf in cur.files}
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
        def verified(name: str, want: str) -> bytes:
            data = fetch(name)
            if want and sha256_bytes(data) != want:
                raise FontError(f"{cur.folder}/{name}: sha256 mismatch (got {sha256_bytes(data)[:12]}..., "
                                f"pinned {want[:12]}...); refusing to install")
            return data

        category, copyright_ = parse_metadata(verified("METADATA.pb", cur.meta_sha256).decode("utf-8", "replace"))
        _write(staging / cur.license_file, verified(cur.license_file, cur.license_sha256))
        opsz = None
        if "display" in cur.roles:
            opsz = float("inf")  # display text: the largest optical size the font offers (clamped to its axis)
        for cf in cur.files:
            data = fetch(cf.name)
            if sha256_bytes(data) != cf.sha256:
                raise FontError(f"{cur.folder}/{cf.name}: sha256 mismatch (got {sha256_bytes(data)[:12]}..., "
                                f"pinned {cf.sha256[:12]}...); refusing to install")
            origin = _origin(cur, cf)
            outputs = ([(w, instantiate(data, cur.family, w, opsz), {"wght": float(w)}) for w in cf.instances]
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
    report = SyncReport()
    with catalog_lock(root):
        for fam in load_catalog(root).families:  # refuse before downloading anything
            if fam.source == "user" and any(fam.id == c.id for c in curated):
                raise FontError(f"your font family {fam.family!r} uses the id {fam.id!r} that the synced Google "
                                "Fonts family needs; re-add yours under another name (`fonts add --family`) and "
                                "remove it from fonts.json first")
    for cur in curated:
        with catalog_lock(root):
            catalog = load_catalog(root)  # re-read: another process may have added fonts meanwhile
            existing = next((f for f in catalog.families if f.id == cur.id), None)
            if not force and _family_ok(root, existing, cur):
                report.unchanged.append(cur.id)
                continue
            if existing is not None and existing.source == "user":
                raise FontError(f"{cur.id!r} is a user font family; refusing to replace it")
            fam = _install_family(root, cur, get, commit)
            catalog.families = [f for f in catalog.families if f.id != cur.id] + [fam]
            catalog.google_fonts_commit = commit
            save_catalog(root, catalog)
            report.installed.append(cur.id)
    return report
