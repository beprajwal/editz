"""The music bed of a reel: the track from the plan's start offset, faded, ducked, at the target loudness.

Mastering (issue #53): measure the integrated loudness with ebur128, apply the gain to the target,
band-limit to what the encoder keeps, hold the peaks with a 4x-oversampled brick-wall limiter (a true-peak limiter) set HEADROOM_DB below the ceiling, encode AAC-LC
48 kHz stereo, and measure the encoded file. AAC overshoots the peaks it is given (more at 192 kbps than at 384,
and more again when re-encoding an already lossy draft), so a file whose true peak is over the ceiling is encoded
again with that much more headroom, up to MAX_ATTEMPTS. The limiter lowers the loudness of peaky material, so a
make-up gain is iterated on the limited PCM first. The report carries what the file measures (`lufs_out`,
`true_peak_out`); compose and export check them (+-1 LU; true peak <= the ceiling).
ebur128 reports at ffmpeg's info level, so these commands don't pass `-loglevel error`.
"""
import math
import os
import re
from pathlib import Path

from editz.edit import MusicCue
from editz.raster import BytesRunner, run_bytes, temp_sibling

SAMPLE_RATE = 48000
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


def _run(cmd: list[str], run: BytesRunner) -> str:
    code, _, err = run(cmd, TIMEOUT, None)
    if code != 0:
        raise AudioError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return err


MAX_GAIN_DB = 24.0


def _trim(dur: float | None) -> str:
    """Cut back to exactly the video's length (resampling and the limiter's look-ahead may pad the tail)."""
    return f",atrim=duration={dur:.6f},asetpts=PTS-STARTPTS" if dur else ""


def _measure(inputs: list[str], chain: str, run: BytesRunner) -> tuple[float, float | None]:
    err = _run(_ff(*inputs, "-vn", "-af", f"{chain}ebur128=peak=true", "-f", "null", "-"), run)
    i, peak = _I.findall(err), _PEAK.findall(err)
    lufs = float(i[-1]) if i else float("-inf")
    return lufs, (float(peak[-1]) if peak else None)


OVERSAMPLE = 192000  # the limiter runs at 4x: it sees (and holds down) the inter-sample peaks a true-peak meter reads
HEADROOM_DB = 1.0  # first try: the limiter's ceiling below the target true peak, for AAC's overshoot
MAX_ATTEMPTS = 3  # encodes: each overshoot adds that overshoot + RETRY_MARGIN_DB of headroom
RETRY_MARGIN_DB = 0.3


def band_limit_hz(kbps: int) -> int:
    """About where ffmpeg's AAC encoder cuts the top off at this bitrate (stereo). Content above it that the encoder
    drops reshapes the transients (Gibbs), so a peak the limiter held at -2 dBTP came back at 0.0 dBTP at 192 kbps
    on the real reel (#53); band-limiting BEFORE the limiter lets it see the waveform the encoder will keep."""
    return 16000 if kbps < 160 else 18000 if kbps < 256 else 20000


def limiter(true_peak_db: float, headroom_db: float, kbps: int = 256) -> str:
    """Band-limit for the encoder, then a true-peak limiter: 4x oversampled brick-wall at (ceiling - headroom),
    back to 48 kHz."""
    lim = max(0.0625, 10 ** ((true_peak_db - headroom_db) / 20))
    return (f"lowpass=f={band_limit_hz(kbps)}:poles=2,aresample={OVERSAMPLE},"
            f"alimiter=limit={lim:.5f}:attack=1:release=50:level=disabled,aresample={SAMPLE_RATE}")


def _master(inputs: list[str], pre: str, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
            what: str, run: BytesRunner, dur: float | None = None) -> dict:
    """Measure, gain to the target, true-peak limit with headroom, encode AAC-LC 48 kHz stereo, then MEASURE THE
    ENCODED FILE: AAC (more at low bitrates, and more again when the input is itself lossy) overshoots the peaks it
    was given by up to ~1 dB, so a file over the ceiling is encoded again with that overshoot (+0.3 dB) more
    headroom, up to MAX_ATTEMPTS encodes (issue #53). Limiting lowers the loudness of peaky material, so a
    make-up gain is found first on the limited PCM (up to 3 rounds, total gain capped at +24 dB). The report has
    what the file measures (`lufs_out`, `true_peak_out`); callers check them."""
    head = f"{pre}," if pre else ""
    measured, tp = _measure(inputs, head, run)
    if not math.isfinite(measured) or measured <= -69.9:
        raise AudioError(f"{what} is silent")
    gain = min(MAX_GAIN_DB, target_lufs - measured)
    headroom = HEADROOM_DB
    got = measured
    attempts = 0
    result: dict = {}
    while True:
        attempts += 1
        # a retry also eases the first 50 ms in: AAC overshoots most on a hard onset out of its priming silence
        lim = ("afade=t=in:d=0.05," if attempts > 1 else "") + limiter(true_peak_db, headroom, kbps)
        for _ in range(3):
            got, _peak = _measure(inputs, f"{head}volume={gain:.3f}dB,{lim},", run)
            residual = target_lufs - got
            if abs(residual) <= 0.2 or not math.isfinite(got) or gain >= MAX_GAIN_DB and residual > 0:
                break
            gain = min(MAX_GAIN_DB, gain + residual)
        tmp = temp_sibling(out)
        try:
            _run(_ff(*inputs, "-vn", "-af", f"{head}volume={gain:.3f}dB,{lim}{_trim(dur)}",
                     "-ac", "2", "-ar", str(SAMPLE_RATE), "-c:a", "aac", "-b:a", f"{kbps}k", "-f", "mp4", str(tmp)),
                 run)
            result = loudness(tmp, run)
            peak_out = result["true_peak"]
            if peak_out is not None and peak_out > true_peak_db and attempts < MAX_ATTEMPTS:
                headroom += peak_out - true_peak_db + RETRY_MARGIN_DB
                continue
            os.chmod(tmp, 0o644)
            os.replace(tmp, out)
            break
        finally:
            tmp.unlink(missing_ok=True)
    return {"input_lufs": measured, "input_true_peak": tp, "normalization": "limited", "gain_db": round(gain, 3),
            "predicted_lufs": round(got, 2), "headroom_db": round(headroom, 2), "attempts": attempts,
            "lufs_out": result.get("lufs"), "true_peak_out": result.get("true_peak"), "target_lufs": target_lufs,
            "true_peak_db": true_peak_db, "kbps": kbps}


def render_bed(track: Path, music: MusicCue, duration_s: float, out: Path, target_lufs: float,
               true_peak_db: float, kbps: int, run: BytesRunner = run_bytes) -> dict:
    """Write the bed (trimmed, padded, faded, ducked, normalised) as AAC to `out`. Returns the mastering report."""
    if not track.is_file():
        raise AudioError(f"music track not found: {track}")
    return _master(["-i", str(track)], bed_filter(music, duration_s), out, target_lufs, true_peak_db, kbps,
                   f"the music from {music.start_s:g}s for {duration_s:g}s ({track.name})", run, dur=duration_s)


def renormalise(src: Path, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
                run: BytesRunner = run_bytes, duration_s: float | None = None) -> dict:
    """A file's audio at another loudness target (export, when a platform's target differs from the draft's)."""
    return _master(["-i", str(src)], "", out, target_lufs, true_peak_db, kbps, f"the audio of {src.name}", run,
                   dur=duration_s)


_I = re.compile(r"^\s*I:\s+(-?[\d.]+|-inf)\s+LUFS", re.M)
_PEAK = re.compile(r"^\s*Peak:\s+(-?[\d.]+|-inf)\s+dBFS", re.M)


def loudness(path: Path, run: BytesRunner = run_bytes) -> dict:
    """Integrated loudness (LUFS) and true peak (dBTP) of a file's first audio stream, via ebur128."""
    err = _run(_ff("-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"), run)
    i, peak = _I.findall(err), _PEAK.findall(err)
    if not i:
        raise AudioError(f"no loudness summary for {path}")
    return {"lufs": float(i[-1]), "true_peak": float(peak[-1]) if peak else None}
