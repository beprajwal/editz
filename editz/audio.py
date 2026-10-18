"""The music bed of a reel: the track from the plan's start offset, faded, ducked, at the target loudness.

Loudness uses ffmpeg's loudnorm in two passes: pass 1 measures the trimmed, faded, ducked bed (integrated
loudness, true peak, loudness range); pass 2 applies those measurements with `linear=true`, which is a plain
gain when it can reach the target without breaking the true-peak ceiling, and loudnorm's dynamic mode when it
can't (its report says which, `normalization`). The target LRA is raised to the bed's own range so loudnorm
never compresses just to meet an LRA. Every result is measured again with `ebur128`; callers accept +-1 LU
(e.g. a click track whose clicks are 0.6 dBTP lands at -13.4 LUFS for a -14 target, in dynamic mode).
loudnorm and ebur128 report at ffmpeg's info level, so these commands don't pass `-loglevel error`.
"""
import json
import math
import os
import re
from pathlib import Path

from editz.edit import MusicCue
from editz.raster import BytesRunner, run_bytes, temp_sibling

SAMPLE_RATE = 48000
SHORT_S = 3.0  # below this loudnorm has too little to gate on: measure with ebur128 and apply a plain gain
RAMP_S = 0.2  # duck in/out ramps
TIMEOUT = 1800


class AudioError(Exception):
    pass


def _n(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") if x else "0"


def duck_filter(start_s: float, end_s: float, gain_db: float) -> str:
    """Lower the level to gain_db between start_s and end_s, with RAMP_S linear ramps outside them."""
    g = 10 ** (gain_db / 20)
    a, b, r = start_s - RAMP_S, end_s + RAMP_S, RAMP_S
    return f"volume='1-{1 - g:.6f}*clip(min((t-{_n(a)})/{_n(r)},({_n(b)}-t)/{_n(r)}),0,1)':eval=frame"


def bed_filter(music: MusicCue, duration_s: float) -> str:
    """Trim + pad to exactly the reel's duration, fades, ducks (reel seconds)."""
    parts = [f"atrim=start={_n(music.start_s)}:duration={_n(duration_s)}", "asetpts=PTS-STARTPTS",
             f"apad=whole_dur={_n(duration_s)}"]
    if music.fade_in_s:
        parts.append(f"afade=t=in:st=0:d={_n(music.fade_in_s)}")
    if music.fade_out_s:
        parts.append(f"afade=t=out:st={_n(max(0.0, duration_s - music.fade_out_s))}:d={_n(music.fade_out_s)}")
    parts += [duck_filter(d.start_s, d.end_s, d.gain_db) for d in music.duck]
    return ",".join(parts)


def _ff(*args: str) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-nostdin", "-y", *args]


def _json_block(stderr: str) -> dict:
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end < start:
        raise AudioError(f"no loudnorm report in ffmpeg's output: {stderr.strip()[-300:]}")
    return json.loads(stderr[start:end + 1])


def _run(cmd: list[str], run: BytesRunner) -> str:
    code, _, err = run(cmd, TIMEOUT, None)
    if code != 0:
        raise AudioError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return err


MAX_GAIN_DB = 24.0


def _trim(dur: float | None) -> str:
    """loudnorm pads its output up to the next 100 ms; cut back to exactly the video's length."""
    return f",atrim=duration={dur:.6f},asetpts=PTS-STARTPTS" if dur else ""


def _measure(inputs: list[str], chain: str, run: BytesRunner) -> tuple[float, float | None]:
    err = _run(_ff(*inputs, "-vn", "-af", f"{chain}ebur128=peak=true", "-f", "null", "-"), run)
    i, peak = _I.findall(err), _PEAK.findall(err)
    lufs = float(i[-1]) if i else float("-inf")
    return lufs, (float(peak[-1]) if peak else None)


def _gain_pass(inputs: list[str], pre: str, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
               what: str, run: BytesRunner, dur: float | None = None) -> dict:
    """Short audio (loudnorm has too little to gate on): measure with ebur128, apply a gain, and keep the peaks
    under the ceiling with a brick-wall limiter (0.5 dB in hand for AAC's overshoot). The limiter lowers the
    loudness of peaky material, so the result is measured again and a make-up gain applied (up to 3 rounds,
    total gain capped at +24 dB). Whatever it reaches is reported; compose refuses a draft >1 LU off."""
    head = f"{pre}," if pre else ""
    measured, tp = _measure(inputs, head, run)
    if not math.isfinite(measured) or measured <= -69.9:
        raise AudioError(f"{what} is silent")
    ceiling = 10 ** ((true_peak_db - 0.5) / 20)
    limiter = f",alimiter=limit={ceiling:.4f}:attack=1:release=30:level=disabled"
    gain = min(MAX_GAIN_DB, target_lufs - measured)
    got = measured
    for _ in range(3):
        got, _peak = _measure(inputs, f"{head}volume={gain:.3f}dB{limiter},", run)
        residual = target_lufs - got
        if abs(residual) <= 0.2 or not math.isfinite(got) or gain >= MAX_GAIN_DB and residual > 0:
            break
        gain = min(MAX_GAIN_DB, gain + residual)
    tmp = temp_sibling(out)
    try:
        _run(_ff(*inputs, "-vn", "-af", f"{head}volume={gain:.3f}dB{limiter},aresample={SAMPLE_RATE}{_trim(dur)}",
                 "-ac", "2", "-c:a", "aac", "-b:a", f"{kbps}k", "-f", "mp4", str(tmp)), run)
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return {"input_lufs": measured, "input_true_peak": tp, "input_lra": 0.0, "normalization": "gain",
            "gain_db": round(gain, 3), "predicted_lufs": round(got, 2), "target_lufs": target_lufs,
            "true_peak_db": true_peak_db}


def _two_pass(inputs: list[str], pre: str, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
              what: str, run: BytesRunner, short: bool = False, dur: float | None = None) -> dict:
    """loudnorm pass 1 (measure `pre`'s output), pass 2 (apply) -> AAC-LC 48 kHz stereo at `out`, atomically."""
    if short:
        return _gain_pass(inputs, pre, out, target_lufs, true_peak_db, kbps, what, run, dur)
    head = f"{pre}," if pre else ""
    m = _json_block(_run(_ff(*inputs, "-vn", "-af",
                             f"{head}loudnorm=I={target_lufs:g}:TP={true_peak_db:g}:LRA=11:print_format=json",
                             "-f", "null", "-"), run))
    if not math.isfinite(float(m["input_i"])) or float(m["input_i"]) < -70:
        raise AudioError(f"{what} is silent")
    lra = min(50, max(11, math.ceil(float(m["input_lra"]) + 1)))
    second = (f"{head}loudnorm=I={target_lufs:g}:TP={true_peak_db:g}:LRA={lra}:measured_I={m['input_i']}:"
              f"measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:"
              f"offset={m['target_offset']}:linear=true:print_format=json,aresample={SAMPLE_RATE}{_trim(dur)}")
    tmp = temp_sibling(out)
    try:
        r = _json_block(_run(_ff(*inputs, "-vn", "-af", second, "-ac", "2", "-c:a", "aac", "-b:a", f"{kbps}k",
                                 "-f", "mp4", str(tmp)), run))
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return {"input_lufs": float(m["input_i"]), "input_true_peak": float(m["input_tp"]),
            "input_lra": float(m["input_lra"]), "normalization": r.get("normalization_type"),
            "target_lufs": target_lufs, "true_peak_db": true_peak_db}


def render_bed(track: Path, music: MusicCue, duration_s: float, out: Path, target_lufs: float,
               true_peak_db: float, kbps: int, run: BytesRunner = run_bytes) -> dict:
    """Write the bed (trimmed, padded, faded, ducked, normalised) as AAC to `out`. Returns the loudnorm report."""
    if not track.is_file():
        raise AudioError(f"music track not found: {track}")
    return _two_pass(["-i", str(track)], bed_filter(music, duration_s), out, target_lufs, true_peak_db, kbps,
                     f"the music from {music.start_s:g}s for {duration_s:g}s ({track.name})", run,
                     short=duration_s < SHORT_S, dur=duration_s)


def renormalise(src: Path, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
                run: BytesRunner = run_bytes, duration_s: float | None = None) -> dict:
    """A file's audio at another loudness target (export, when a platform's target differs from the draft's)."""
    return _two_pass(["-i", str(src)], "", out, target_lufs, true_peak_db, kbps, f"the audio of {src.name}", run,
                     short=duration_s is not None and duration_s < SHORT_S, dur=duration_s)


_I = re.compile(r"^\s*I:\s+(-?[\d.]+|-inf)\s+LUFS", re.M)
_PEAK = re.compile(r"^\s*Peak:\s+(-?[\d.]+|-inf)\s+dBFS", re.M)


def loudness(path: Path, run: BytesRunner = run_bytes) -> dict:
    """Integrated loudness (LUFS) and true peak (dBTP) of a file's first audio stream, via ebur128."""
    err = _run(_ff("-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"), run)
    i, peak = _I.findall(err), _PEAK.findall(err)
    if not i:
        raise AudioError(f"no loudness summary for {path}")
    return {"lufs": float(i[-1]), "true_peak": float(peak[-1]) if peak else None}
