"""Footage by capture time (#59): when each source was shot, and the --since/--until range that picks sources.

A source's capture time is, in order:
1. `filename`: the Insta360 name `[PRO_]VID_YYYYMMDD_HHMMSS_*` (also IMG_/LRV_), the camera's local clock;
2. `metadata`: the container's `creation_time` tag (ffprobe; UTC, converted to local time);
3. `mtime`: the file's modification time (local time).
All times are naive local datetimes, the way a user types them. Everything here is plain Python + ffprobe, the
same on Linux and macOS.
"""
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from editz.proc import run_capture
from editz.project import Project, ProjectError

Origin = Literal["filename", "metadata", "mtime"]
_NAME_TIME = re.compile(r"^(?:PRO_)?(?:VID|IMG|LRV)_(?P<date>\d{8})_(?P<time>\d{6})(?:_|\.|$)", re.I)
FFPROBE_TIMEOUT = 60


class FootageError(Exception):
    pass


def from_filename(name: str) -> datetime | None:
    m = _NAME_TIME.match(Path(name).name)
    if not m:
        return None
    try:
        return datetime.strptime(m["date"] + m["time"], "%Y%m%d%H%M%S")
    except ValueError:  # VID_20251399_... : a name that looks right but isn't a date
        return None


def _local(dt: datetime) -> datetime:
    """An aware datetime as naive local time; a naive one is already local."""
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo is not None else dt


def creation_time(tags: dict) -> datetime | None:
    """ffprobe's `creation_time` tag (format first, then any stream), as local time."""
    for raw in [(tags.get("format") or {}).get("tags", {}).get("creation_time"),
                *[(s.get("tags") or {}).get("creation_time") for s in tags.get("streams") or []]]:
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(str(raw).strip())
        except ValueError:
            continue
        if dt.year > 1970:  # cameras with no clock write 1970-01-01 or 1904-01-01
            return _local(dt)
    return None


def ffprobe_json(path: Path, run=run_capture) -> dict | None:
    """ffprobe's format + streams, or None when ffprobe is missing or can't read the file."""
    try:
        code, out, _ = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                            str(path)], FFPROBE_TIMEOUT)
        return json.loads(out) if code == 0 else None
    except (OSError, ValueError):
        return None


@dataclass
class Capture:
    when: datetime
    origin: Origin


def capture_time(path: Path, probe: Callable[[Path], dict | None] = ffprobe_json) -> Capture | None:
    """When this file was shot: filename, else container creation_time, else mtime (None: unreadable)."""
    if (dt := from_filename(path.name)) is not None:
        return Capture(dt, "filename")
    if path.exists():
        info = probe(path)
        if info and (dt := creation_time(info)) is not None:
            return Capture(dt, "metadata")
        try:
            return Capture(datetime.fromtimestamp(os.stat(path).st_mtime), "mtime")
        except OSError:
            return None
    return None


# ---- --since / --until ------------------------------------------------------------------------------------


def parse_when(text: str, end: bool = False) -> tuple[datetime, bool]:
    """An ISO date or datetime (local time) -> (bound, inclusive). A date-only end bound covers that whole day:
    it becomes the next midnight, exclusive."""
    t = text.strip()
    try:
        if len(t) == 10:
            d = date.fromisoformat(t)
            start = datetime(d.year, d.month, d.day)
            return (start + timedelta(days=1), False) if end else (start, True)
        return _local(datetime.fromisoformat(t)), True
    except ValueError:
        raise FootageError(f"{text!r} is not an ISO date or datetime (e.g. 2025-07-12 or 2025-07-12T13:00)") from None


@dataclass(frozen=True)
class TimeRange:
    since: datetime | None = None
    until: datetime | None = None
    until_inclusive: bool = True

    @classmethod
    def parse(cls, since: str | None, until: str | None) -> "TimeRange":
        a = parse_when(since)[0] if since else None
        b, inclusive = parse_when(until, end=True) if until else (None, True)
        if a is not None and b is not None and (b < a or (b == a and not inclusive)):
            raise FootageError(f"--until {until} is before --since {since}")
        return cls(a, b, inclusive)

    @property
    def active(self) -> bool:
        return self.since is not None or self.until is not None

    def __contains__(self, when: datetime) -> bool:
        if self.since is not None and when < self.since:
            return False
        if self.until is not None and (when > self.until if self.until_inclusive else when >= self.until):
            return False
        return True

    def describe(self) -> str:
        parts = []
        if self.since is not None:
            parts.append(f"from {self.since:%Y-%m-%d %H:%M:%S}")
        if self.until is not None:
            parts.append(("to " if self.until_inclusive else "before ") + f"{self.until:%Y-%m-%d %H:%M:%S}")
        return " ".join(parts) or "any time"


# ---- per source -------------------------------------------------------------------------------------------


@dataclass
class Footage:
    id: str
    kind: str
    files: list[str]
    when: datetime | None
    origin: Origin | None
    duration_s: float | None
    width: int | None
    height: int | None

    def to_json(self) -> dict:
        return {"id": self.id, "kind": self.kind, "files": self.files,
                "captured": self.when.isoformat(timespec="seconds") if self.when else None, "origin": self.origin,
                "duration_s": None if self.duration_s is None else round(self.duration_s, 3),
                "width": self.width, "height": self.height}


def _from_probe_json(info: dict | None) -> tuple[float | None, int | None, int | None]:
    if not info:
        return None, None, None
    v = next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"), None)
    dur = (info.get("format") or {}).get("duration") or (v or {}).get("duration")
    try:
        dur = float(dur) if dur is not None else None
    except ValueError:
        dur = None
    return dur, (int(v["width"]) if v and v.get("width") else None), (int(v["height"]) if v and v.get("height") else None)


def footage(project: Project, kinds: tuple[str, ...] = ("video",), details: bool = True,
            probe: Callable[[Path], dict | None] = ffprobe_json) -> list[Footage]:
    """Every source of these kinds with its capture time; with `details`, its duration and resolution (from
    probe.json when the project was probed, else ffprobe on the file)."""
    from editz.probe import load_probe

    probed = load_probe(project).sources if details else {}
    out = []
    for s in project.manifest.sources:
        if s.kind not in kinds:
            continue
        try:
            path = project.host_path(s.files[0])
        except ProjectError:
            path = project.sources_dir / s.files[0]  # drive not mounted: the file name still dates it
        cache: dict[str, dict | None] = {}

        def once(p: Path, cache=cache) -> dict | None:
            if "info" not in cache:
                cache["info"] = probe(p)
            return cache["info"]

        cap = capture_time(path, once)
        dur = w = h = None
        if details:
            p = probed.get(s.id)
            if p is not None and p.ok:
                dur = p.duration_ms / 1000 if p.duration_ms else None
                w, h = (p.stream_width or p.width) or None, (p.stream_height or p.height) or None
            elif path.exists():
                dur, w, h = _from_probe_json(once(path))
        out.append(Footage(s.id, s.kind, list(s.files), cap.when if cap else None, cap.origin if cap else None,
                           dur, w, h))
    return out


def in_range(items: list[Footage], window: TimeRange) -> list[Footage]:
    """Footage shot inside the window; with no window, all of it. Undated footage never matches a window."""
    if not window.active:
        return list(items)
    return [f for f in items if f.when is not None and f.when in window]
