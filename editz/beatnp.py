"""Beat analysis with numpy only (no librosa/numba/scipy): the editz backend of `editz beats`.

The same recipe as librosa's default beat tracker, so results are comparable:
- onset strength: mean over mel bands of the positive 1-frame difference of the log-power mel spectrogram
  (Slaney mel scale, 128 bands, 2048-point FFT, 512 hop);
- tempo: autocorrelation of the onset envelope over 8.9 s windows, averaged, weighted by a log-normal prior
  centred on 120 BPM (1 octave wide), parabolic peak refinement;
- octave correction (issue #56): halve or double the estimate towards 110 BPM when the onsets half-way between
  the beats say so (octave_correct);
- beats: Ellis (2007) dynamic programming with a tightness-100 log-ratio penalty, then weak beats trimmed at both ends.
Frame t is centred on sample t * hop (reflect padding), as in librosa.
"""
import numpy as np

N_FFT = 2048
N_MELS = 128
RMS_FRAME = 2048
TIGHTNESS = 100.0
LOCAL_STD_OCTAVES = 0.5


def _hz_to_mel(f: np.ndarray) -> np.ndarray:
    f = np.asarray(f, dtype=np.float64)
    mel = f / (200.0 / 3)
    logstep = np.log(6.4) / 27.0
    big = f >= 1000.0
    mel[big] = 15.0 + np.log(f[big] / 1000.0) / logstep
    return mel


def _mel_to_hz(m: np.ndarray) -> np.ndarray:
    m = np.asarray(m, dtype=np.float64)
    f = m * (200.0 / 3)
    logstep = np.log(6.4) / 27.0
    big = m >= 15.0
    f[big] = 1000.0 * np.exp(logstep * (m[big] - 15.0))
    return f


def mel_filterbank(sr: int, n_fft: int = N_FFT, n_mels: int = N_MELS) -> np.ndarray:
    """(n_mels, n_fft // 2 + 1) triangular filters, Slaney-normalised (constant energy per band)."""
    freqs = np.linspace(0.0, sr / 2.0, n_fft // 2 + 1)
    pts = _mel_to_hz(np.linspace(_hz_to_mel(np.array([0.0]))[0], _hz_to_mel(np.array([sr / 2.0]))[0], n_mels + 2))
    fdiff = np.diff(pts)
    ramps = pts[:, None] - freqs[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    fb = np.maximum(0.0, np.minimum(lower, upper))
    return (fb * (2.0 / (pts[2:n_mels + 2] - pts[:n_mels]))[:, None]).astype(np.float32)


def _frames(y: np.ndarray, hop: int, n_fft: int, pad_mode: str) -> tuple[np.ndarray, int]:
    pad = n_fft // 2
    yp = np.pad(y, pad, mode=pad_mode)  # type: ignore[call-overload]
    n = 1 + (len(yp) - n_fft) // hop
    return np.lib.stride_tricks.sliding_window_view(yp, n_fft)[::hop][:n], n


def mel_power(y: np.ndarray, sr: int, hop: int) -> np.ndarray:
    """(n_mels, frames) mel power spectrogram, computed in chunks to bound memory."""
    frames, n = _frames(y.astype(np.float32, copy=False), hop, N_FFT, "reflect")
    window = np.hanning(N_FFT + 1)[:-1].astype(np.float32)
    fb = mel_filterbank(sr)
    out = np.empty((N_MELS, n), dtype=np.float32)
    step = 1024
    for s in range(0, n, step):
        spec = np.fft.rfft(frames[s:s + step] * window, axis=1)
        power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
        out[:, s:s + step] = fb @ power.T
    return out


def onset_strength(y: np.ndarray, sr: int, hop: int) -> np.ndarray:
    """Onset envelope with one value per `hop` samples (frame i is centred on sample i * hop). The 46 ms window
    makes frame times lead the sound; refine_beats() puts the beats back onto the attacks."""
    s = mel_power(y, sr, hop)
    db = 10.0 * np.log10(np.maximum(1e-10, s))
    db = np.maximum(db, db.max() - 80.0)
    env = np.zeros(db.shape[1], dtype=np.float64)
    if db.shape[1] > 1:
        env[1:] = np.maximum(0.0, np.diff(db, axis=1)).mean(axis=0)
    return env


def rms(y: np.ndarray, hop: int, frame: int = RMS_FRAME) -> np.ndarray:
    """Root-mean-square per frame (zero padding, centred frames)."""
    yp = np.pad(y.astype(np.float64), frame // 2)
    c = np.concatenate([[0.0], np.cumsum(yp ** 2)])
    n = 1 + (len(yp) - frame) // hop
    idx = np.arange(n) * hop
    return np.sqrt(np.maximum(0.0, (c[idx + frame] - c[idx]) / frame))


def _autocorr(seg: np.ndarray) -> np.ndarray | None:
    """Energy-normalised autocorrelation of a zero-mean segment, or None for a flat one."""
    seg = seg - seg.mean()
    energy = float(seg @ seg)
    if energy < 1e-12:
        return None
    spec = np.fft.rfft(seg, 2 * len(seg))
    return np.fft.irfft(spec.real ** 2 + spec.imag ** 2)[:len(seg)] / energy


def _bpm_from_autocorr(ac: np.ndarray, sr: int, hop: int, start_bpm: float, std_octaves: float,
                       bpm_min: float, bpm_max: float) -> float:
    lags = np.arange(1, len(ac))
    bpms = 60.0 * sr / (hop * lags)
    prior = np.exp(-0.5 * ((np.log2(bpms) - np.log2(start_bpm)) / std_octaves) ** 2)
    score = np.where((bpms >= bpm_min) & (bpms <= bpm_max), ac[lags] * prior, -np.inf)
    k = int(np.argmax(score))
    if not np.isfinite(score[k]) or ac[lags[k]] <= 0:
        return 0.0
    lag = float(lags[k])
    if 1 <= k < len(lags) - 1:  # parabolic refinement on the raw autocorrelation
        a, b, c = ac[lags[k] - 1], ac[lags[k]], ac[lags[k] + 1]
        denom = a - 2 * b + c
        if denom < 0:
            lag += 0.5 * (a - c) / denom
    return 60.0 * sr / (hop * lag)


def estimate_bpm(onset: np.ndarray, sr: int, hop: int, start_bpm: float = 120.0, std_octaves: float = 1.0,
                 win: int = 384, bpm_min: float = 40.0, bpm_max: float = 240.0) -> float:
    """Tempo from the mean local autocorrelation of the onset envelope, with a log-normal prior; 0.0 if none."""
    n = len(onset)
    win = min(win, n)
    if win < 16:
        return 0.0
    total = np.zeros(win)
    count = 0
    for s in range(0, max(1, n - win + 1), max(1, win // 2)):
        ac = _autocorr(onset[s:s + win])
        if ac is not None:
            total += ac
            count += 1
    if count == 0:
        return 0.0
    return _bpm_from_autocorr(total / count, sr, hop, start_bpm, std_octaves, bpm_min, bpm_max)


def tempo_curve(onset: np.ndarray, sr: int, hop: int, global_bpm: float, win: int = 256, step: int = 64,
                start_bpm: float = 120.0, std_octaves: float = 1.0) -> np.ndarray | None:
    """Per-frame tempo for tracks whose tempo changes: local estimates (6 s windows, median-smoothed), or None when
    they all stay within 4% of the global tempo (the usual case: track with one fixed period)."""
    n = len(onset)
    if n < 2 * win or global_bpm <= 0:
        return None
    centers, bpms = [], []
    for s in range(0, n - win + 1, step):
        ac = _autocorr(onset[s:s + win])
        # local windows lean on the global tempo (a 0.35-octave prior around it): a breakdown or a busy fill must not
        # read as 4/3 or 2/3 of the tempo (Funkorama's intro did), while a real change (120 -> 150) still wins
        b = (_bpm_from_autocorr(ac, sr, hop, global_bpm, LOCAL_STD_OCTAVES, 40.0, 240.0) if ac is not None
             else 0.0)
        while b > 0 and b > global_bpm * 1.414:  # the same octave as the (octave-corrected) global tempo
            b /= 2
        while b > 0 and b < global_bpm / 1.414:
            b *= 2
        if b > 0:
            centers.append(s + win // 2)
            bpms.append(b)
    if len(bpms) < 3:
        return None
    arr = np.array(bpms)
    smooth = np.array([np.median(arr[max(0, i - 2):i + 3]) for i in range(len(arr))])
    curve = np.interp(np.arange(n), centers, smooth)
    if float(np.max(np.abs(curve / global_bpm - 1.0))) <= 0.04:
        return None
    return curve


def track_beats(onset: np.ndarray, bpm: float | np.ndarray, sr: int, hop: int,
                tightness: float = TIGHTNESS) -> np.ndarray:
    """Beat frames by Ellis (2007) dynamic programming (bpm: one tempo, or one per frame); empty if the envelope is flat."""
    n = len(onset)
    std = float(onset.std())
    bpm_arr = np.broadcast_to(np.asarray(bpm, dtype=np.float64), (n,))
    if n == 0 or std < 1e-9 or float(bpm_arr.min()) <= 0:
        return np.array([], dtype=int)
    periods = 60.0 * sr / hop / bpm_arr
    period = float(np.median(periods))
    odf = onset / std
    kernel_t = np.arange(-int(round(period)), int(round(period)) + 1)
    local = np.convolve(odf, np.exp(-0.5 * (kernel_t * 32.0 / period) ** 2), mode="same")
    cum = np.zeros(n)
    back = np.full(n, -1, dtype=int)
    thresh = 0.01 * float(local.max())
    first = True
    for i in range(n):
        pi = float(periods[i])
        lo, hi = max(0, i - int(round(2 * pi))), i - int(round(pi / 2))
        if hi >= lo:
            cand = cum[lo:hi + 1] - tightness * np.log((i - np.arange(lo, hi + 1)) / pi) ** 2
            k = int(np.argmax(cand))
            best, loc = float(cand[k]), lo + k
        else:
            best, loc = 0.0, -1
        cum[i] = local[i] + best if loc >= 0 else local[i]
        if first and local[i] < thresh:
            back[i] = -1
        else:
            back[i] = loc
            first = False
    # last beat: the final local maximum whose cumulative score is at least half the median peak
    peaks = np.flatnonzero((cum[1:-1] > cum[:-2]) & (cum[1:-1] >= cum[2:])) + 1 if n > 2 else np.array([n - 1])
    if len(peaks) == 0:
        peaks = np.array([int(np.argmax(cum))])
    keep = peaks[cum[peaks] >= 0.5 * np.median(cum[peaks])]
    tail = int(keep[-1]) if len(keep) else int(peaks[-1])
    beats = [tail]
    while back[beats[-1]] >= 0:
        beats.append(int(back[beats[-1]]))
    frames = np.array(beats[::-1], dtype=int)
    # trim weak beats at both ends
    if len(frames) > 2:
        smooth = np.convolve(local[frames], np.hanning(5), mode="same")
        limit = 0.5 * float(np.sqrt(np.mean(smooth ** 2)))
        lo = 0
        while lo < len(frames) and smooth[lo] < limit:
            lo += 1
        hi = len(frames)
        while hi > lo and smooth[hi - 1] < limit:
            hi -= 1
        frames = frames[lo:hi]
    return frames


OCTAVE_CENTRE_BPM = 110.0  # where a short-form edit wants its beat: walking-to-dancing tempo
OCTAVE_RANGE = (55.0, 210.0)
SUBDIVISION_RATIO = 0.85  # halve only when the off-beats are weaker than this share of the beats (a subdivision)
DOUBLE_RATIO = 0.5  # double only when the in-between onsets reach this share (beats 2 and 4 under-read as off-beats)


def _strength_at(onset: np.ndarray, frames: np.ndarray) -> np.ndarray:
    n = len(onset)
    return np.array([onset[max(0, f - 2):min(n, f + 3)].max() for f in frames if 0 <= f < n])


def offbeat_ratio(onset: np.ndarray, bpm: float, sr: int, hop: int) -> float | None:
    """Track beats at `bpm` and compare the onsets half-way between them with the onsets on them (medians):
    ~1 when the half-way points are beats too (the tempo is really twice this), well under 1 when they are a
    weaker subdivision or empty. None when the grid is too short to tell."""
    frames = track_beats(onset, bpm, sr, hop)
    if len(frames) < 8:
        return None
    on = _strength_at(onset, frames)
    off = _strength_at(onset, (frames[:-1] + frames[1:]) // 2)
    med_on = float(np.median(on))
    return float(np.median(off)) / med_on if med_on > 1e-12 else None


def _octaves_from_centre(bpm: float) -> float:
    return abs(float(np.log2(bpm / OCTAVE_CENTRE_BPM)))


def octave_correct(onset: np.ndarray, bpm: float, sr: int, hop: int) -> tuple[float, str]:
    """Fix a tempo estimate that is off by an octave (issue #56: Funkorama, ~100 BPM, came out 200.8).

    The autocorrelation can't tell a beat from its eighth notes when the eighths are busy, so the two candidates
    next to the estimate are weighed on the beat grid itself:
    - halve (T -> T/2) when T/2 is nearer the 110 BPM centre AND, on the T/2 grid, the in-between onsets are
      clearly weaker than the beats (median ratio < 0.85): the fast pulse is a subdivision;
    - double (T -> 2T) when 2T is nearer the centre AND there are real onsets in between (ratio >= 0.5; a snare on
      2 and 4 under a kick on 1 and 3 reads about 0.6): the estimate locked onto every other beat.
    Both sides need the prior: a 120 BPM drum loop's half grid also reads ~0.75, but 60 is further from 110.
    A tempo whose alternative is outside 55-210 BPM, or whose evidence is ambiguous, is kept as it is."""
    lo, hi = OCTAVE_RANGE
    if bpm <= 0:
        return bpm, "none"
    half, double = bpm / 2, bpm * 2
    if half >= lo and _octaves_from_centre(half) < _octaves_from_centre(bpm):
        r = offbeat_ratio(onset, half, sr, hop)
        if r is not None and r < SUBDIVISION_RATIO:
            return half, f"halved (off-beats at {r:.2f} of the beats)"
    if double <= hi and _octaves_from_centre(double) < _octaves_from_centre(bpm):
        r = offbeat_ratio(onset, bpm, sr, hop)
        if r is not None and r >= DOUBLE_RATIO:
            return double, f"doubled (in-between onsets at {r:.2f} of the beats)"
    return bpm, "kept"


def analyse_audio(y: np.ndarray, sr: int, hop: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """(onset envelope, beat frames, rms per frame, tempo estimate in BPM, octave-corrected)."""
    onset = onset_strength(y, sr, hop)
    bpm, _how = octave_correct(onset, estimate_bpm(onset, sr, hop), sr, hop)
    if bpm <= 0:
        return onset, np.array([], dtype=int), rms(y, hop), bpm
    curve = tempo_curve(onset, sr, hop, bpm)
    frames = track_beats(onset, bpm if curve is None else curve, sr, hop)
    return onset, frames, rms(y, hop), bpm


def refine_beats(y: np.ndarray, beats_s: np.ndarray, sr: int, before: float = 0.010, after: float = 0.060,
                 min_rise: float = 4.0, fraction: float = 0.6, context: float = 0.060) -> np.ndarray:
    """Snap each grid beat onto its attack, conservatively.

    Frame times lead the sound by up to half the 46 ms window, so the attack is searched only in a small window
    (10 ms before to 60 ms after the grid time). The detector compares the energy of a 5 ms block with the mean
    block energy of the preceding 60 ms: a sustained tone (a bass bed) only ever rises about 2x over its own
    recent past, a real attack far more. The beat moves to the EARLIEST position where that rise reaches
    `fraction` of the window's biggest rise, and only if the biggest rise is at least `min_rise` times (6 dB).
    Otherwise the grid time stands (plus the mean frame lead), so the grid never gets worse.
    """
    if len(beats_s) == 0:
        return beats_s
    block = max(2, int(round(0.005 * sr)))
    ctx = int(round(context * sr))
    step = max(1, block // 4)
    c = np.concatenate([[0.0], np.cumsum(y.astype(np.float64) ** 2)])
    ends = np.arange(block, len(y) + 1, step)  # window (end - block, end]
    now = c[ends] - c[ends - block]
    past_end = ends - block
    past_start = np.maximum(0, past_end - ctx)
    span = np.maximum(1, past_end - past_start)
    past = (c[past_end] - c[past_start]) / span * block  # mean energy of a block-sized slice of the preceding context
    attack = np.log(now + 1e-9) - np.log(past + 1e-9)
    lead = N_FFT / 4.0 / sr  # mean lead of a centred frame: a quarter window
    out = []
    for t in beats_s:
        lo = int(np.searchsorted(ends, (t - before) * sr))
        hi = int(np.searchsorted(ends, (t + after) * sr))
        seg = attack[lo:hi]
        if len(seg) == 0 or seg.max() < np.log(min_rise):
            out.append(t + lead)
            continue
        k = lo + int(np.argmax(seg >= fraction * seg.max()))
        out.append(float(ends[k]) / sr)
    refined = np.array(out)
    keep = np.concatenate([[True], np.diff(refined) > 0.05])  # two beats collapsed onto one attack
    return refined[keep]
