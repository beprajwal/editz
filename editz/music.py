"""The music library: music/ (any audio files) + music/music.json.

`scan` adds every audio file under music/ (except .cache/) and refreshes the analysis (bpm, duration, energy)
of files whose content or analysis changed (a new beats ANALYSIS_VERSION re-reads every track). It never touches title/artist/mood/genre/tags of an existing entry, so hand edits to
music.json survive re-scans. Files under music/trending/ are tagged `trending`, the rest
`no-copyright`. "Trending" is per platform: `platforms` lists where (reels, shorts, tiktok); empty means
any. Mood tags start from a BPM/energy heuristic and are meant to be edited. Tags, moods and genres are free-form
(normalised to lower-case-with-dashes); `attribution` is the credit line a CC BY track needs (audio_cue.txt).
"""
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from editz.beats import BeatInfo, BeatsError, beats_for
from editz.fsutil import read_json, write_json

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"}
KNOWN_TAGS = ("trending", "no-copyright")  # the ones editz itself sets and reads; any other tag is free-form


def _tag(v: str) -> str:
    """Free-form tag/mood/genre: lower case, words joined by '-', up to 40 characters."""
    t = re.sub(r"[^a-z0-9]+", "-", v.strip().lower()).strip("-")
    if not t or len(t) > 40:
        raise ValueError(f"tag {v!r} must have 1-40 letters/digits")
    return t


Tag = Annotated[str, AfterValidator(_tag)]
Platform = Literal["reels", "shorts", "tiktok"]
PLATFORMS: tuple[str, ...] = ("reels", "shorts", "tiktok")
Analyser = Callable[[Path, Path], BeatInfo]


class MusicError(Exception):
    pass


class Track(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    path: str  # relative to the music folder
    title: str
    artist: str | None = None
    tags: Annotated[list[Tag], Field(max_length=24)]  # trending / no-copyright, plus any free-form tags
    platforms: list[Platform] = []  # where the track is trending / meant for; empty = any platform
    mood: Annotated[list[Tag], Field(max_length=24)] = []
    genre: Annotated[list[Tag], Field(max_length=24)] = []
    source: Literal["local", "jamendo"] = "local"
    jamendo_id: str | None = None
    license_url: str | None = None
    attribution: Annotated[str, Field(max_length=500)] | None = None  # credit line to post with the reel (CC BY)
    sha256: str
    duration_s: float
    bpm: float
    energy_mean: float


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    tracks: list[Track] = []

    def find(self, key: str) -> Track | None:
        for t in self.tracks:
            if key in (t.id, t.path):
                return t
        return None


@dataclass
class ScanReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # "<path>: <why>" for files that could not be analysed


def catalog_path(music_dir: Path) -> Path:
    return music_dir / "music.json"


def cache_dir(music_dir: Path) -> Path:
    return music_dir / ".cache" / "beats"


def load_catalog(music_dir: Path) -> Catalog:
    path = catalog_path(music_dir)
    return Catalog.model_validate(read_json(path)) if path.exists() else Catalog()


def save_catalog(music_dir: Path, catalog: Catalog) -> None:
    catalog.tracks.sort(key=lambda t: t.id)
    write_json(catalog_path(music_dir), catalog.model_dump(mode="json"))


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "track"


def mood_tags(bpm: float, energy: list[float], energy_mean: float) -> list[str]:
    """Rough first guess; edit music.json to taste."""
    if bpm >= 125 and energy_mean >= 0.5:
        moods = ["energetic"]
    elif bpm >= 105:
        moods = ["upbeat"]
    elif bpm < 90 and energy_mean < 0.35:
        moods = ["calm"]
    else:
        moods = ["chill"]
    if energy:
        ordered = sorted(energy)
        spread = ordered[int(0.9 * (len(ordered) - 1))] - ordered[int(0.1 * (len(ordered) - 1))]
        if spread >= 0.5:
            moods.append("dramatic")
    return moods


def audio_files(music_dir: Path) -> list[Path]:
    if not music_dir.exists():
        return []
    return sorted(p for p in music_dir.rglob("*")
                  if p.is_file() and p.suffix.lower() in AUDIO_EXTS and ".cache" not in p.relative_to(music_dir).parts)


def unique_id(catalog: Catalog, base: str) -> str:
    ids = {t.id for t in catalog.tracks}
    if base not in ids:
        return base
    n = 2
    while f"{base}-{n}" in ids:
        n += 1
    return f"{base}-{n}"


def new_track(catalog: Catalog, music_dir: Path, path: Path, info: BeatInfo, **extra) -> Track:
    rel = path.relative_to(music_dir)
    tag: Tag = "trending" if rel.parts[0] == "trending" else "no-copyright"
    fields = {
        "id": unique_id(catalog, slug(path.stem)), "path": rel.as_posix(), "title": path.stem, "tags": [tag],
        "mood": mood_tags(info.bpm, info.energy, info.energy_mean),
        "sha256": info.sha256, "duration_s": info.duration_s, "bpm": info.bpm, "energy_mean": info.energy_mean,
    }
    fields.update(extra)
    return Track(**fields)


def scan(music_dir: Path, analyse: Analyser = beats_for) -> tuple[Catalog, ScanReport]:
    catalog = load_catalog(music_dir)
    report = ScanReport()
    by_path = {t.path: t for t in catalog.tracks}
    seen: set[str] = set()
    for path in audio_files(music_dir):
        rel = path.relative_to(music_dir).as_posix()
        seen.add(rel)  # an undecodable file keeps its existing catalogue entry
        try:
            info = analyse(path, cache_dir(music_dir))
        except BeatsError as e:
            report.skipped.append(f"{rel}: {e}")
            continue
        existing = by_path.get(rel)
        if existing is None:
            track = new_track(catalog, music_dir, path, info)
            catalog.tracks.append(track)
            by_path[rel] = track
            report.added.append(track.id)
        elif (existing.sha256, existing.duration_s, existing.bpm, existing.energy_mean) != (
                info.sha256, info.duration_s, info.bpm, info.energy_mean):  # new content, or a newer analysis (#56)
            existing.sha256, existing.duration_s = info.sha256, info.duration_s
            existing.bpm, existing.energy_mean = info.bpm, info.energy_mean
            report.updated.append(existing.id)
        else:
            report.unchanged.append(existing.id)
    for t in list(catalog.tracks):
        if t.path not in seen:
            catalog.tracks.remove(t)
            report.removed.append(t.id)
    save_catalog(music_dir, catalog)
    return catalog, report


def same_content(a: Path, b: Path, chunk: int = 1 << 20) -> bool:
    """Byte-for-byte comparison in chunks (tracks can be large)."""
    if a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as fa, b.open("rb") as fb:
        while True:
            ca, cb = fa.read(chunk), fb.read(chunk)
            if ca != cb:
                return False
            if not ca:
                return True


def license_name(url: str | None) -> str:
    """'http://creativecommons.org/licenses/by-nc-sa/3.0/' -> 'CC BY-NC-SA 3.0'; '-' when unknown."""
    if not url:
        return "-"
    parts = [p for p in url.split("/licenses/")[-1].split("/") if p]
    if "/licenses/" not in url or not parts:
        return url
    return "CC " + parts[0].upper() + (f" {parts[1]}" if len(parts) > 1 else "")


def add_track(
    music_dir: Path, src: Path, trending: bool = False, mood: list[str] | None = None, title: str | None = None,
    platforms: list[str] | None = None, analyse: Analyser = beats_for,
) -> Track:
    """Copy src into music/ (music/trending/ with trending) unless it is already there, then catalogue it."""
    unknown = sorted(set(platforms or []) - set(PLATFORMS))
    if unknown:
        raise MusicError(f"unknown platform(s) {', '.join(unknown)}; use {', '.join(PLATFORMS)}")
    src = src.expanduser().resolve()
    if not src.is_file() or src.suffix.lower() not in AUDIO_EXTS:
        raise MusicError(f"not an audio file ({', '.join(sorted(AUDIO_EXTS))}): {src}")
    root = music_dir.resolve()
    if root in src.parents:
        dest = src
    else:
        dest = root / ("trending" if trending else "") / src.name
        if dest.exists() and not same_content(dest, src):
            raise MusicError(f"{dest} already exists with different content")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            part = dest.with_name(dest.name + ".part")
            try:
                shutil.copy2(src, part)
                part.replace(dest)
            except BaseException:
                part.unlink(missing_ok=True)
                raise
    catalog = load_catalog(root)
    rel = dest.relative_to(root).as_posix()
    info = analyse(dest, cache_dir(root))
    track = catalog.find(rel)
    if track is None:
        track = new_track(catalog, root, dest, info)
        catalog.tracks.append(track)
    if trending and "trending" not in track.tags:
        track.tags = ["trending"]
    if mood:
        track.mood = mood
    if title:
        track.title = title
    if platforms:
        track.platforms = list(dict.fromkeys(platforms))
    save_catalog(root, catalog)
    return track


def resolve_track(music_dir: Path, key: str) -> Path:
    """A catalogue id, a path relative to music/, or any file path."""
    track = load_catalog(music_dir).find(key)
    if track is not None:
        path = music_dir / track.path
        if not path.resolve().is_relative_to(music_dir.resolve()):
            raise MusicError(f"catalogue entry {track.id!r} points outside the music folder: {track.path}")
        return path
    p = Path(key).expanduser()
    if p.is_file():
        return p
    raise MusicError(f"no track {key!r} in {catalog_path(music_dir)} and no such file")


def resolve_plan_track(music_dir: Path, key: str) -> Path:
    """A track named by an (agent-written) plan: a catalogue id, or a path inside the music folder. Absolute,
    `~` and `..` paths are refused, and symlinks may not lead out of the folder."""
    track = load_catalog(music_dir).find(key)
    if track is not None:
        return resolve_track(music_dir, key)
    p = Path(key)
    if p.is_absolute() or key.startswith("~") or ".." in p.parts:
        raise MusicError(f"music track {key!r} must be a catalogue id or a path inside {music_dir}")
    path = music_dir / p
    if not path.resolve().is_relative_to(music_dir.resolve()):
        raise MusicError(f"music track {key!r} resolves outside {music_dir}")
    if not path.is_file():
        raise MusicError(f"no track {key!r} in {catalog_path(music_dir)} and no such file in {music_dir}")
    return path
