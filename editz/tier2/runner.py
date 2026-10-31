"""The host side of the Tier 2 I/O contract (spec §11.3–11.4): frames → .npy chunks + job.json → one sandbox run
→ checked output chunks → frames, plus the double-run determinism gate, structured failures and the render cache.

Footage never enters the container: the host decodes exactly the frames needed (ffmpeg) into a private job folder.
The container sees /in (job.json and chunks, read-only), /code/processor.py (read-only) and an empty /out. Every
byte that comes back is untrusted: sizes, .npy headers, dtypes, shapes and result.json are checked before use.
Video in and out is streamed one chunk at a time, so a reel-sized clip never sits in memory whole.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

import numpy as np

from editz.config import FxConfig
from editz.fx.reference import RenderError
from editz.raster import ffmpeg_argv
from editz.tier2.astcheck import Tier2StaticError, check_processor
from editz.tier2.sandbox import (FxProfile, Run, build_fx_run_cmd, default_run, job_mounts, new_job_dir,
                                 remove_job)

API = 1
MAX_CHUNK = 48
MAX_RESULT_BYTES = 256 * 1024
MAX_FRAMES = 100000
NPY_HEADER_MAX = 4096
ERROR_CLASSES = ("timeout", "oom", "exception", "contract", "ast", "nondeterministic", "unavailable")
CONTAINER_PATHS = ("/in", "/out", "/code", "/tmp", "/opt/fxhost", "/usr/local/lib/python3")
_ABS = re.compile(r"(?<![\w.~>])/(?:[\w.@+-]+/)*[\w.@+-]+")


class Tier2Failure(RenderError):
    """A structured Tier 2 failure: what the agent sees (as a tool error) and what attempts.jsonl records."""

    def __init__(self, gate: str, error_class: str, message: str, traceback_tail: list[str] | None = None):
        assert error_class in ERROR_CLASSES
        self.gate, self.error_class = gate, error_class
        self.message = message[:600]
        self.traceback_tail = [line[:300] for line in (traceback_tail or [])][-20:]
        super().__init__(f"{gate} {error_class}: {self.message}")

    def result(self) -> dict:
        return {"gate": self.gate, "error_class": self.error_class, "message": self.message,
                "traceback_tail": self.traceback_tail}


def scrub(text: str, roots: dict[str, str] | None = None, limit: int = 600) -> str:
    """No host path reaches an agent: known roots become short names, any other absolute path that is not a
    container path is cut to its last part (spec §11.4, as runner.scrub does for agent errors)."""
    for root, name in sorted({**(roots or {}), str(Path.home()): "~"}.items(), key=lambda kv: -len(kv[0])):
        if root:
            text = text.replace(root, name)

    def cut(m):
        path = m.group(0)
        return path if path.startswith(CONTAINER_PATHS) else path.rsplit("/", 1)[-1]
    text = _ABS.sub(cut, text)
    return text if len(text) <= limit else text[:limit - 3] + "..."


@dataclass(frozen=True)
class FxJob:
    """One processor applied to one clip (or one transition pair)."""

    kind: str  # effect | filter | transition
    code: bytes  # processor.py
    params: dict
    fps: Fraction
    seed: int = 0
    beats: tuple[float, ...] = ()
    clip_start_s: float = 0.0

    def __post_init__(self):
        if self.kind not in ("effect", "filter", "transition"):
            raise ValueError(f"Tier 2 cannot render kind {self.kind}")
        if not 0 <= self.seed < 2**63:
            raise ValueError("seed out of range")


@dataclass
class FxRun:
    frames: np.ndarray | None
    sha256: str
    ms_per_frame: float
    elapsed_s: float
    runs: int = 1
    log: str = ""
    stats: dict = field(default_factory=dict)


class _Hash:
    """sha256 over the frame geometry then the raw frame bytes: the same value whole or chunk by chunk."""

    def __init__(self, shape: tuple[int, ...]):
        self.digest = hashlib.sha256(json.dumps([list(shape), "uint8"]).encode())

    def update(self, chunk: np.ndarray) -> None:
        self.digest.update(np.ascontiguousarray(chunk).data)

    def hexdigest(self) -> str:
        return self.digest.hexdigest()


def frames_sha256(frames: np.ndarray) -> str:
    h = _Hash(frames.shape)
    h.update(frames)
    return h.hexdigest()


def _npy_header(path: Path) -> tuple[tuple, bool, np.dtype]:
    with path.open("rb") as handle:
        version = np.lib.format.read_magic(handle)
        if version not in ((1, 0), (2, 0)):
            raise ValueError(f"unsupported .npy version {version}")
        reader = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
        return reader(handle, max_header_size=NPY_HEADER_MAX)


class _Job:
    """A private job folder: chunks are added one by one, then job.json and processor.py close it."""

    def __init__(self, spec: FxJob, root: Path | None):
        self.spec, self.dir = spec, new_job_dir(root)
        self.names: list[str] = []
        self.b_names: list[str] = []
        self.counts: list[int] = []
        self.geometry: tuple[int, int] | None = None
        self.in_bytes = 0

    def add(self, a: np.ndarray, b: np.ndarray | None = None) -> None:
        if (self.spec.kind == "transition") != (b is not None):
            raise ValueError("transitions take two inputs; effects and filters one")
        for arr, name in ((a, "a"), (b, "b")):
            if arr is None:
                continue
            if (not isinstance(arr, np.ndarray) or arr.dtype != np.uint8 or arr.ndim != 4 or arr.shape[3] != 3
                    or not 1 <= arr.shape[0] <= MAX_CHUNK):
                raise ValueError(f"{name} chunks must be uint8 [1..{MAX_CHUNK}, H, W, 3]")
            if self.geometry is not None and arr.shape[1:3] != self.geometry:
                raise ValueError("every chunk must have the same frame size")
            self.geometry = arr.shape[1:3]
        if b is not None and b.shape != a.shape:
            raise ValueError("transition inputs must have the same shape")
        if sum(self.counts) + a.shape[0] > MAX_FRAMES or len(self.names) >= 9999:
            raise ValueError(f"a Tier 2 job holds at most {MAX_FRAMES} frames")
        index = len(self.names)
        for arr, name, names in ((a, f"f{index:04d}.npy", self.names), (b, f"b{index:04d}.npy", self.b_names)):
            if arr is None:
                continue
            path = self.dir / "in" / name
            np.save(path, np.ascontiguousarray(arr), allow_pickle=False)
            os.chmod(path, 0o644)
            names.append(name)
            if names is self.names:
                self.in_bytes += path.stat().st_size
        self.counts.append(int(a.shape[0]))

    @property
    def frames(self) -> int:
        return sum(self.counts)

    def finish(self, limits: dict) -> None:
        if not self.names:
            raise ValueError("a Tier 2 job needs at least one frame")
        frac = Fraction(self.spec.fps).limit_denominator(100000)
        height, width = self.geometry
        payload = {"api": API, "kind": self.spec.kind, "fps": f"{frac.numerator}/{frac.denominator}",
                   "size": [width, height], "frames": self.frames, "chunks": self.names,
                   "params": self.spec.params, "seed": int(self.spec.seed),
                   "beats": [float(x) for x in self.spec.beats], "clip_start_s": float(self.spec.clip_start_s),
                   "limits": limits}
        if self.b_names:
            payload["b_chunks"] = self.b_names
        (self.dir / "in" / "job.json").write_text(json.dumps(payload, allow_nan=False, sort_keys=True))
        (self.dir / "code" / "processor.py").write_bytes(self.spec.code)
        for path in (self.dir / "in" / "job.json", self.dir / "code" / "processor.py"):
            os.chmod(path, 0o644)

    def execute(self, fx: FxConfig, cli: str, run: Run, timeout: float, out: str) -> dict:
        roots = {str(self.dir): "<job>"}
        cmd = build_fx_run_cmd(cli, fx.image, FxProfile.from_config(fx), ["run", "--job", "/in/job.json"],
                               job_mounts(self.dir, out))
        start = time.monotonic()
        code, _, stderr = run(cmd, timeout)
        elapsed = time.monotonic() - start
        result = _result(self.dir / out, code, stderr, roots)
        self._check_outputs(out)
        ms = result.get("ms_per_frame")
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not math.isfinite(ms) or ms < 0:
            raise Tier2Failure("G1", "contract", "result.json has no valid ms_per_frame")
        if result.get("frames") != self.frames:
            raise Tier2Failure("G2", "contract", f"the sandbox processed {result.get('frames')} of {self.frames} frames")
        return {"ms_per_frame": float(ms), "elapsed_s": elapsed,
                "log": scrub(str(result.get("log", ""))[:8192], roots, 2000)}

    def _check_outputs(self, out: str) -> None:
        out_dir = self.dir / out
        entries = list(out_dir.iterdir())
        extra = sorted(p.name for p in entries if p.name not in set(self.names) | {"result.json"})
        if extra:
            raise Tier2Failure("G2", "contract", f"the processor left unexpected files in /out: {', '.join(extra[:5])}")
        if sum(p.lstat().st_size for p in entries) > 2 * self.in_bytes + MAX_RESULT_BYTES:
            raise Tier2Failure("G2", "contract", "the output is larger than twice the input")
        for name, count in zip(self.names, self.counts):
            path = out_dir / name
            expected = (count, *self.geometry, 3)
            if path.is_symlink() or not path.is_file():
                raise Tier2Failure("G2", "contract", f"{name} is missing from /out")
            try:
                shape, fortran, dtype = _npy_header(path)
            except (ValueError, OSError) as exc:
                raise Tier2Failure("G2", "contract", f"{name}: unreadable .npy header ({str(exc)[:200]})") from None
            if dtype != np.uint8 or fortran or tuple(shape) != expected:
                raise Tier2Failure("G2", "contract", f"{name}: got {dtype} {tuple(shape)}, expected uint8 {expected}")

    def outputs(self, out: str) -> Iterator[np.ndarray]:
        for name, count in zip(self.names, self.counts):
            data = np.load(self.dir / out / name, allow_pickle=False)
            if data.dtype != np.uint8 or data.shape != (count, *self.geometry, 3):
                raise Tier2Failure("G2", "contract", f"{name}: the array disagrees with its header")
            yield data

    def output_sha256(self, out: str) -> str:
        h = _Hash((self.frames, *self.geometry, 3))
        for chunk in self.outputs(out):
            h.update(chunk)
        return h.hexdigest()


def _result(out_dir: Path, code: int, stderr: str, roots: dict) -> dict:
    path = out_dir / "result.json"
    if code == 124:
        raise Tier2Failure("G1", "timeout", "the processor exceeded its wall-clock limit and was killed")
    if code == 137 and not path.is_file():
        raise Tier2Failure("G1", "oom", "the sandbox ran out of memory and was killed")
    if path.is_symlink() or not path.is_file():
        raise Tier2Failure("G1", "exception", f"the sandbox exited {code} without a result: "
                                              f"{scrub(stderr.strip()[-400:], roots)}")
    raw = path.read_bytes()[:MAX_RESULT_BYTES + 1]
    if len(raw) > MAX_RESULT_BYTES:
        raise Tier2Failure("G1", "contract", "result.json exceeds its size cap")
    try:
        result = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except ValueError:
        raise Tier2Failure("G1", "contract", "result.json is not valid JSON") from None
    if not isinstance(result, dict):
        raise Tier2Failure("G1", "contract", "result.json is not an object")
    if result.get("ok") is not True:
        error_class = result.get("error_class")
        if error_class not in ("oom", "exception", "contract"):
            error_class = "exception"
        tail = result.get("traceback_tail")
        tail = [scrub(str(x), roots, 300) for x in tail] if isinstance(tail, list) else []
        raise Tier2Failure("G1", error_class, scrub(str(result.get("message", "")), roots), tail)
    if code != 0:
        raise Tier2Failure("G1", "exception", f"the sandbox exited {code} after reporting success")
    return result


def _static(spec: FxJob, enabled: bool) -> None:
    if not enabled:
        return
    try:
        check_processor(spec.code, spec.kind)
    except Tier2StaticError as exc:
        raise Tier2Failure("G0", "ast", str(exc)) from None


def _limits(timeout: float) -> dict:
    return {"cpu_s": int(math.ceil(timeout)) + 5, "state_bytes": 64 << 20}


def _nondeterministic(changed: str) -> Tier2Failure:
    return Tier2Failure("G7", "nondeterministic", f"two runs on the same input differ ({changed}); seed randomness "
                                                  "with ctx.rng, never time or unseeded generators")


def _run_job(job: _Job, fx: FxConfig, cli: str, run: Run, timeout: float, repeat: bool) -> FxRun:
    first = job.execute(fx, cli, run, timeout, "out")
    digest = job.output_sha256("out")
    if repeat:
        job.execute(fx, cli, run, timeout, "out2")
        second = job.output_sha256("out2")
        if second != digest:
            changed = sum(int(np.any(x != y)) for x, y in zip(job.outputs("out"), job.outputs("out2")))
            raise _nondeterministic(f"{changed} of {len(job.names)} chunks")
    return FxRun(None, digest, first["ms_per_frame"], first["elapsed_s"], runs=2 if repeat else 1, log=first["log"])


def run_once(spec: FxJob, a: np.ndarray, b: np.ndarray | None = None, *, fx: FxConfig, cli: str,
             timeout: float | None = None, run: Run = default_run, root: Path | None = None, repeat: bool = False,
             _static_check: bool = True) -> FxRun:
    """One sandbox run of a processor over in-memory frames, chunked, in one container (state carries across
    chunks); with repeat, a second fresh container must give bit-identical frames (G7).
    (`_static_check=False` exists only for the security tests that prove the sandbox layers hold on their own.)"""
    if not isinstance(a, np.ndarray) or a.dtype != np.uint8 or a.ndim != 4 or a.shape[3] != 3:
        raise ValueError("frames must be uint8 [N, H, W, 3]")
    if (spec.kind == "transition") != (b is not None):
        raise ValueError("transitions take two inputs; effects and filters one")
    if b is not None and (not isinstance(b, np.ndarray) or b.shape != a.shape or b.dtype != np.uint8):
        raise ValueError("transition inputs must have the same shape")
    _static(spec, _static_check)
    chunk = min(fx.chunk_frames, MAX_CHUNK)
    timeout = timeout or fx.timeout_s
    job = _Job(spec, root)
    try:
        for start in range(0, a.shape[0], chunk):
            job.add(a[start:start + chunk], None if b is None else b[start:start + chunk])
        job.finish(_limits(timeout))
        result = _run_job(job, fx, cli, run, timeout, repeat)
        result.frames = np.concatenate(list(job.outputs("out")))
        return result
    finally:
        remove_job(job.dir)


def run_checked(spec: FxJob, a: np.ndarray, b: np.ndarray | None = None, **kwargs) -> FxRun:
    """run_once with the double-run gate (G7)."""
    return run_once(spec, a, b, repeat=True, **kwargs)


# ---- video in, video out (streamed) -------------------------------------------------------------------------------


def _rate(fps) -> str:
    frac = Fraction(fps).limit_denominator(100000)
    return f"{frac.numerator}/{frac.denominator}"


def _decode_argv(path: Path, width: int, height: int, frames: int, fps, start_s: float = 0.0) -> list[str]:
    vf = (f"fps={_rate(fps)},scale={width}:{height}:force_original_aspect_ratio=increase,"
          f"crop={width}:{height},tpad=stop_mode=clone:stop={frames},format=rgb24")
    return ffmpeg_argv("-threads", "1", *(["-ss", f"{start_s:.6f}"] if start_s else []), "-i", str(path), "-an",
                       "-vf", vf, "-frames:v", str(frames), "-threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")


def _encode_argv(width: int, height: int, frames: int, fps, out: Path, max_bytes: int) -> list[str]:
    return ffmpeg_argv("-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", _rate(fps), "-i", "-",
                       "-an", "-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                       "-threads", "1", "-pix_fmt", "yuv420p", "-video_track_timescale", "90000",
                       "-fs", str(max_bytes), str(out))


def decode_chunks(path: Path, width: int, height: int, frames: int, fps, chunk: int, *, timeout: float = 300,
                  start_s: float = 0.0) -> Iterator[np.ndarray]:
    """Exactly `frames` RGB frames at width x height and fps (scaled to cover and centre-cropped; the last frame is
    repeated if the source is short), `chunk` frames at a time."""
    size = width * height * 3
    proc = subprocess.Popen(_decode_argv(path, width, height, frames, fps, start_s), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    try:
        left = frames
        while left:
            n = min(chunk, left)
            raw = proc.stdout.read(n * size)
            if len(raw) != n * size:
                break
            yield np.frombuffer(raw, dtype=np.uint8).reshape(n, height, width, 3)
            left -= n
            if time.monotonic() > deadline:
                raise RenderError("decoding the Tier 2 input timed out")
        if left:
            proc.kill()
            err = proc.stderr.read().decode(errors="replace")
            raise RenderError(f"decoding the Tier 2 input stopped {left} frames short: {err.strip()[-300:]}")
        proc.stdout.close()
        err = proc.stderr.read().decode(errors="replace")
        if proc.wait(timeout=max(1, deadline - time.monotonic())) != 0:
            raise RenderError(f"decoding the Tier 2 input failed: {err.strip()[-300:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def decode_frames(path: Path, width: int, height: int, frames: int, fps, *, timeout: float = 300,
                  start_s: float = 0.0) -> np.ndarray:
    return np.concatenate(list(decode_chunks(path, width, height, frames, fps, MAX_CHUNK, timeout=timeout,
                                             start_s=start_s)))


def encode_chunks(chunks, width: int, height: int, frames: int, fps, out: Path, *, timeout: float = 300,
                  max_bytes: int = 4 << 30) -> Path:
    """Lossless x264 (qp 0) yuv420p at the job's fps, exactly as Tier 1 renders are written."""
    proc = subprocess.Popen(_encode_argv(width, height, frames, fps, out, max_bytes), stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for chunk in chunks:
            proc.stdin.write(np.ascontiguousarray(chunk).data)
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace")
        code = proc.wait(timeout=timeout)
    except (BrokenPipeError, subprocess.TimeoutExpired) as exc:
        proc.kill()
        proc.wait()
        raise RenderError(f"encoding the Tier 2 output failed: {exc}") from None
    if code != 0 or not out.is_file() or not 0 < out.stat().st_size < max_bytes:
        raise RenderError(f"encoding the Tier 2 output failed ({code}): {err.strip()[-300:]}")
    return out


def encode_frames(frames: np.ndarray, fps, out: Path, *, timeout: float = 300, max_bytes: int = 4 << 30) -> Path:
    n, height, width, _ = frames.shape
    return encode_chunks([frames], width, height, n, fps, out, timeout=timeout, max_bytes=max_bytes)


def file_stamp(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def cache_key(asset_sha256: str, params: dict, inputs: list[Path], extra: dict | None = None) -> str:
    """The render cache key: (asset hash, params, input clip stamp) plus the frame geometry and timing."""
    blob = json.dumps({"asset": asset_sha256, "params": params, "inputs": [file_stamp(p) for p in inputs],
                       "extra": extra or {}, "api": API}, sort_keys=True, allow_nan=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def render_video(spec: FxJob, inputs: list[Path], out: Path, *, width: int, height: int, frames: int,
                 fx: FxConfig, cli: str, asset_sha256: str, cache_dir: Path | None = None, timeout: float | None = None,
                 run: Run = default_run, repeat: bool = True, root: Path | None = None,
                 start_s: float = 0.0) -> dict:
    """Decode the input clip(s) chunk by chunk, run the processor in the sandbox (twice: G7), re-encode to `out`.
    With a cache_dir, a render whose key (asset hash, params, input stamps, geometry) is cached is reused bit for
    bit and no container runs."""
    if (spec.kind == "transition") != (len(inputs) == 2):
        raise ValueError("transitions take two input clips; effects and filters one")
    key = cache_key(asset_sha256, spec.params, inputs, {"w": width, "h": height, "frames": frames,
                                                         "fps": _rate(spec.fps), "seed": spec.seed,
                                                         "beats": list(spec.beats), "clip_start": spec.clip_start_s,
                                                         "start": start_s})
    cached = cache_dir / f"{key}.mp4" if cache_dir is not None else None
    if cached is not None and cached.is_file():
        out.write_bytes(cached.read_bytes())
        os.utime(cached)  # most recently used: the size cap removes the oldest renders first
        return {"cached": True, "key": key}
    _static(spec, True)
    chunk = min(fx.chunk_frames, MAX_CHUNK)
    timeout = timeout or fx.timeout_s
    job = _Job(spec, root)
    try:
        streams = [decode_chunks(p, width, height, frames, spec.fps, chunk, start_s=start_s) for p in inputs]
        for parts in zip(*streams):
            job.add(parts[0], parts[1] if len(parts) == 2 else None)
        if job.frames != frames:
            raise RenderError(f"decoded {job.frames} of {frames} frames")
        job.finish(_limits(timeout))
        result = _run_job(job, fx, cli, run, timeout, repeat)
        encode_chunks(job.outputs("out"), width, height, frames, spec.fps, out)
    finally:
        remove_job(job.dir)
    if cached is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_name(f".{key}.tmp")
        tmp.write_bytes(out.read_bytes())
        tmp.replace(cached)
        prune_cache(cache_dir, fx.cache_mb * 1024 * 1024, keep=cached)
    return {"cached": False, "key": key, "sha256": result.sha256, "ms_per_frame": result.ms_per_frame,
            "elapsed_s": result.elapsed_s, "runs": result.runs, "log": result.log}


def prune_cache(cache_dir: Path, max_bytes: int, keep: Path | None = None) -> list[Path]:
    """Hold the render cache to max_bytes: least recently used renders (and stale temp files) go first; `keep`
    (the render just written) stays even if it alone is over the cap."""
    entries = []
    for path in cache_dir.glob("*.mp4"):
        try:
            entries.append((path.stat().st_mtime, path.stat().st_size, path))
        except OSError:
            continue
    removed = []
    for tmp in cache_dir.glob(".*.tmp"):
        try:
            if time.time() - tmp.stat().st_mtime > 3600:
                tmp.unlink()
                removed.append(tmp)
        except OSError:
            pass
    total = sum(size for _, size, _ in entries)
    for _, size, path in sorted(entries):
        if total <= max_bytes:
            break
        if keep is not None and path == keep:
            continue
        try:
            path.unlink()
            total -= size
            removed.append(path)
        except OSError:
            pass
    return removed


def record_attempt(path: Path, entry: dict, max_bytes: int = 16 * 1024 * 1024) -> None:
    """Append one failed attempt to attempts.jsonl (never offered; spec §3.3). Bounded, append-only, no symlinks."""
    line = (json.dumps(entry, sort_keys=True, allow_nan=False, default=str) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if os.fstat(fd).st_size + len(line) > max_bytes:
            return
        os.write(fd, line)
    finally:
        os.close(fd)
