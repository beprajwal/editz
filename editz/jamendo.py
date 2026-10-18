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
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from editz.beats import BeatsError, beats_for
from editz.music import (
    Analyser, MusicError, Track, cache_dir, load_catalog, new_track, save_catalog, slug, unique_id,
)

API = "https://api.jamendo.com/v3.0/tracks/"
HttpGet = Callable[[str], bytes]
Download = Callable[[str, Path], None]


def http_get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 (fixed https URL)
        return r.read()


DEFAULT_MAX_BYTES = 50 * 1024 * 1024


def allowed_download_url(url: str) -> bool:
    """Only https URLs on jamendo.com or a subdomain are fetched (the API's `audiodownload` field is data)."""
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and (host == "jamendo.com" or host.endswith(".jamendo.com"))


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_download_url(newurl):
            raise urllib.error.URLError(f"redirect to a non-Jamendo URL refused: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, dest: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
    """Download to <dest>.part and rename on success; the .part file is removed on any failure."""
    if not allowed_download_url(url):
        raise MusicError(f"refusing to download from {url!r}: only https://*.jamendo.com is allowed")
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        opener = urllib.request.build_opener(_SafeRedirect)
        with opener.open(url, timeout=120) as r, part.open("wb") as f:  # noqa: S310 (https + host checked)
            size = 0
            while chunk := r.read(1 << 16):
                size += len(chunk)
                if size > max_bytes:
                    raise MusicError(f"download exceeds the {max_bytes // (1024 * 1024)} MB limit")
                f.write(chunk)
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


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


def search_url(client_id: str, mood: str, limit: int, bpm: tuple[float, float] | None, offset: int = 0) -> str:
    params = {
        "client_id": client_id, "format": "json", "limit": str(limit), "order": "popularity_total",
        "fuzzytags": mood, "include": "musicinfo", "audiodlformat": "mp32",
    }
    if bpm:
        params["speed"] = speed_bucket(*bpm)
    if offset:
        params["offset"] = str(offset)
    return f"{API}?{urllib.parse.urlencode(params)}"


def bpm_fits(bpm: float, lo: float, hi: float) -> bool:
    return any(lo <= b <= hi for b in (bpm, bpm * 2, bpm / 2))


def _search(get: HttpGet, url: str) -> dict:
    try:
        data = json.loads(get(url))
    except (OSError, ValueError) as e:
        raise MusicError(f"Jamendo request failed: {e}") from e
    headers = data.get("headers", {})
    if headers.get("status") != "success":
        raise MusicError(f"Jamendo error: {headers.get('error_message') or headers}")
    return data


def fetch(
    music_dir: Path, client_id: str, mood: str, limit: int = 5, bpm: tuple[float, float] | None = None,
    get: HttpGet = http_get, fetch_file: Download | None = None, analyse: Analyser = beats_for,
    max_pages: int = 5, max_bytes: int = DEFAULT_MAX_BYTES,
) -> tuple[list[Track], list[str]]:
    """Download up to `limit` tracks for a mood, paging through results (at most `max_pages` requests).

    Returns (tracks added, skip messages). The catalog is saved after every track, so an interrupted or
    failing run keeps what it already downloaded."""
    if not client_id:
        raise MusicError("set [music] jamendo_client_id in config.toml (free at https://devportal.jamendo.com)")
    if fetch_file is None:
        def fetch_file(url: str, dest: Path) -> None:
            download(url, dest, max_bytes)
    catalog = load_catalog(music_dir)
    known = {t.jamendo_id for t in catalog.tracks if t.jamendo_id}
    root = music_dir.resolve()
    added: list[Track] = []
    skipped: list[str] = []
    seen: set[str] = set()
    try:
        for page in range(max_pages):
            data = _search(get, search_url(client_id, mood, limit, bpm, offset=page * limit))
            results = data.get("results", [])
            fresh = [r for r in results if str(r.get("id")) not in seen]
            if not fresh:
                break  # empty page, or the server ignored the offset
            for r in fresh:
                if len(added) >= limit:
                    break
                _one(r, root, mood, bpm, catalog, known, seen, added, skipped, fetch_file, analyse)
            if len(added) >= limit or len(results) < limit:
                break
    finally:
        save_catalog(music_dir, catalog)
    return added, skipped


def _one(r, root, mood, bpm, catalog, known, seen, added, skipped, fetch_file, analyse) -> None:
    jid = str(r.get("id", ""))
    name = str(r.get("name") or jid)
    seen.add(jid)
    if not jid.isdigit():
        skipped.append(f"{name}: invalid track id {jid!r}")
        return
    if jid in known:
        skipped.append(f"{name}: already in the library")
        return
    url = r.get("audiodownload")
    if not r.get("audiodownload_allowed") or not url:
        skipped.append(f"{name}: download not allowed")
        return
    if not allowed_download_url(url):
        skipped.append(f"{name}: download URL {url!r} is not an https jamendo.com URL")
        return
    dest = root / "jamendo" / f"{jid}-{slug(name)}.mp3"
    if not dest.resolve().is_relative_to(root):
        skipped.append(f"{name}: refusing a destination outside the music folder")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        fetch_file(url, dest)
    except (OSError, MusicError) as e:
        skipped.append(f"{name}: download failed ({e})")
        return
    try:
        info = analyse(dest, cache_dir(root))
    except BeatsError as e:
        dest.unlink(missing_ok=True)
        skipped.append(f"{name}: cannot analyse ({e})")
        return
    if bpm and not bpm_fits(info.bpm, *bpm):
        dest.unlink()
        skipped.append(f"{name}: {info.bpm:g} BPM is outside {bpm[0]:g}-{bpm[1]:g}")
        return
    mi = r.get("musicinfo")
    mi = mi if isinstance(mi, dict) else {}  # Jamendo sends null or [] when it has no music info
    tags = mi.get("tags")
    tags = tags if isinstance(tags, dict) else {}
    track = new_track(
        catalog, root, dest, info, id=unique_id(catalog, slug(name)), title=name,
        artist=r.get("artist_name"), source="jamendo",
        jamendo_id=jid, license_url=r.get("license_ccurl"), genre=list(tags.get("genres", [])),
    )
    track.mood = sorted({mood, *track.mood})
    catalog.tracks.append(track)
    known.add(jid)
    added.append(track)
    save_catalog(root, catalog)
