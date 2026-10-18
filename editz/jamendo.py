"""editz music fetch: Creative Commons tracks from the Jamendo API v3.0 into music/jamendo/.

GET https://api.jamendo.com/v3.0/tracks/ with:
  client_id      from [music] jamendo_client_id (free at https://devportal.jamendo.com)
  format=json, limit=<n> (max 200), order=popularity_total
  fuzzytags=<mood>          OR-match on Jamendo's tags (e.g. chill, energetic, happy, epic)
  speed=<bucket>            only with --bpm: verylow <80, low <100, medium <120, high <140, veryhigh
  include=musicinfo         genres and vartags in the response
  audiodlformat=mp32        VBR mp3 download (the `audiodownload` URL)
Response: {"headers": {"status": "success"|"failed", "error_message", "results_count"}, "results": [
  {"id", "name", "duration", "artist_name", "audiodownload", "audiodownload_allowed", "license_ccurl",
   "musicinfo": {"tags": {"genres": [...], "vartags": [...]}}}]}
Tracks whose measured BPM (or its double/half) falls outside --bpm are deleted again.
"""
import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from editz.beats import beats_for
from editz.music import (
    Analyser, MusicError, Track, cache_dir, load_catalog, new_track, save_catalog, slug, unique_id,
)

API = "https://api.jamendo.com/v3.0/tracks/"
HttpGet = Callable[[str], bytes]
Download = Callable[[str, Path], None]


def http_get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 (fixed https URL)
        return r.read()


def download(url: str, dest: Path) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as r, part.open("wb") as f:  # noqa: S310
        while chunk := r.read(1 << 16):
            f.write(chunk)
    part.replace(dest)


def speed_bucket(bpm_lo: float, bpm_hi: float) -> str:
    mid = (bpm_lo + bpm_hi) / 2
    for limit, name in ((80, "verylow"), (100, "low"), (120, "medium"), (140, "high")):
        if mid < limit:
            return name
    return "veryhigh"


def parse_bpm_range(text: str) -> tuple[float, float]:
    try:
        lo, hi = (float(x) for x in text.split("-"))
    except ValueError as e:
        raise MusicError(f"--bpm must look like 100-130, got {text!r}") from e
    if not 0 < lo <= hi:
        raise MusicError(f"--bpm range must be increasing and positive, got {text!r}")
    return lo, hi


def search_url(client_id: str, mood: str, limit: int, bpm: tuple[float, float] | None) -> str:
    params = {
        "client_id": client_id, "format": "json", "limit": str(limit), "order": "popularity_total",
        "fuzzytags": mood, "include": "musicinfo", "audiodlformat": "mp32",
    }
    if bpm:
        params["speed"] = speed_bucket(*bpm)
    return f"{API}?{urllib.parse.urlencode(params)}"


def bpm_fits(bpm: float, lo: float, hi: float) -> bool:
    return any(lo <= b <= hi for b in (bpm, bpm * 2, bpm / 2))


def fetch(
    music_dir: Path, client_id: str, mood: str, limit: int = 5, bpm: tuple[float, float] | None = None,
    get: HttpGet = http_get, fetch_file: Download = download, analyse: Analyser = beats_for,
) -> tuple[list[Track], list[str]]:
    """Download up to `limit` tracks for a mood. Returns (tracks added, skip messages)."""
    if not client_id:
        raise MusicError("set [music] jamendo_client_id in config.toml (free at https://devportal.jamendo.com)")
    try:
        data = json.loads(get(search_url(client_id, mood, limit, bpm)))
    except (OSError, ValueError) as e:
        raise MusicError(f"Jamendo request failed: {e}") from e
    headers = data.get("headers", {})
    if headers.get("status") != "success":
        raise MusicError(f"Jamendo error: {headers.get('error_message') or headers}")
    catalog = load_catalog(music_dir)
    known = {t.jamendo_id for t in catalog.tracks if t.jamendo_id}
    added: list[Track] = []
    skipped: list[str] = []
    for r in data.get("results", []):
        jid, name = str(r["id"]), r.get("name", str(r["id"]))
        if jid in known:
            skipped.append(f"{name}: already in the library")
            continue
        if not r.get("audiodownload_allowed") or not r.get("audiodownload"):
            skipped.append(f"{name}: download not allowed")
            continue
        dest = music_dir / "jamendo" / f"{jid}-{slug(name)}.mp3"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            fetch_file(r["audiodownload"], dest)
        except OSError as e:
            skipped.append(f"{name}: download failed ({e})")
            continue
        info = analyse(dest, cache_dir(music_dir))
        if bpm and not bpm_fits(info.bpm, *bpm):
            dest.unlink()
            skipped.append(f"{name}: {info.bpm:g} BPM is outside {bpm[0]:g}-{bpm[1]:g}")
            continue
        tags = r.get("musicinfo", {}).get("tags", {})
        track = new_track(
            catalog, music_dir, dest, info, id=unique_id(catalog, slug(name)), title=name,
            artist=r.get("artist_name"), source="jamendo",
            jamendo_id=jid, license_url=r.get("license_ccurl"), genre=list(tags.get("genres", [])),
        )
        track.mood = sorted({mood, *track.mood})
        catalog.tracks.append(track)
        known.add(jid)
        added.append(track)
    save_catalog(music_dir, catalog)
    return added, skipped
