"""Validation gates and previews for `sound` assets (engine `synth`, v0.9 issues #90/#91).

Sounds are rendered in-process by editz.sfx, so the gates are numeric: G0 static (payload, patch wiring, every
value in bounds at each parameter sample), G1 renders (within the render time cap), G7 determinism (two renders
are sample-identical), G8 A/V (exact sample count for the declared length at 48 kHz, true peak <= -1 dBTP before
the mix, |DC| <= 0.01, no NaN, not silent) and G9 cost (render wall time). The visual gates G2-G6 and G10 don't
apply and say so. Beat-length sounds are checked at the reference tempo, REFERENCE_BPM.
"""
import hashlib
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from editz import __version__
from editz.assetlib.canonical import verify_content
from editz.assetlib.models import Manifest, resolve_params
from editz import sfx

REFERENCE_BPM = 120.0
MAX_DC = 0.01
RENDER_VERSION = 1


@dataclass(frozen=True)
class SoundPreview:
    wav: Path
    waveform: Path
    stats: dict

    @property
    def audio(self) -> Path:
        return self.wav


def prepare_sound(manifest, payload) -> tuple[Manifest, sfx.Patch, bool]:
    """Static checks shared by previews and validation: (manifest, patch, packaged)."""
    from editz.assetlib.builtins import BUILTIN_NAMES, builtin_asset
    manifest = Manifest.model_validate_json(manifest.model_dump_json())
    verify_content(manifest, payload)
    if manifest.kind != "sound" or manifest.engine != "synth":
        raise sfx.SynthError("a sound asset uses engine synth")
    if set(payload) != {"patch.json"}:
        raise sfx.SynthError("a synth sound's payload is exactly patch.json")
    if len(payload["patch.json"]) > 64 * 1024:
        raise sfx.SynthError("patch.json exceeds 64 KiB")
    packaged = False
    if manifest.name in BUILTIN_NAMES:
        shipped, shipped_payload = builtin_asset(manifest.name)
        packaged = (manifest.provenance.origin == "builtin" and manifest.content_sha256 == shipped.content_sha256
                    and payload == shipped_payload)
        if not packaged:
            raise sfx.SynthError("built-in asset names are reserved")
    if manifest.requires:
        raise sfx.SynthError("a synth sound has no dependencies")
    for name, spec in manifest.params.items():
        if spec.animatable:
            raise sfx.SynthError(f"param {name}: sound params are not animatable")
    return manifest, sfx.parse_patch(payload["patch.json"]), packaged


def render_sound(manifest, payload, params=None, *, seed=None, bpm=REFERENCE_BPM) -> sfx.Rendered:
    manifest, patch, _ = prepare_sound(manifest, payload)
    values = resolve_params(manifest.params, params or {})
    return sfx.render(patch, values, seed=sfx.seed_for(manifest.content_sha256) if seed is None else seed, bpm=bpm)


def stats(r: sfx.Rendered) -> dict:
    """What a model (and the review page) is told about a render."""
    x = r.samples
    env = np.abs(x).max(axis=0)
    tenth = [round(20 * math.log10(max(float(c.max()), 1e-9)), 1) for c in np.array_split(env, 10)]
    return {"seconds": round(r.seconds, 4), "samples": r.frames, "channels": int(x.shape[0]),
            "peak_s": round(r.peak_s, 4), "true_peak_db": r.true_peak_db, "rms_db": r.rms_db, "dc": r.dc,
            "envelope_db_per_tenth": tenth}


def preview_sound(manifest, payload, workdir: Path, *, params=None, bpm=REFERENCE_BPM) -> SoundPreview:
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    r = render_sound(manifest, payload, params, bpm=bpm)
    wav, png = workdir / "audio.wav", workdir / "waveform.png"
    wav.write_bytes(sfx.wav_bytes(r.samples))
    png.write_bytes(sfx.waveform_png(r.samples))
    return SoundPreview(wav, png, stats(r))


def _g8(r: sfx.Rendered, want: int) -> dict:
    finite = bool(np.all(np.isfinite(r.samples)))
    checks = {"samples": r.frames == want, "true_peak": r.true_peak_db <= sfx.TRUE_PEAK_DB,
              "dc": r.dc <= MAX_DC, "finite": finite, "audible": float(np.max(np.abs(r.samples))) > 1e-4}
    return {"passed": all(checks.values()), "checks": checks, "samples": r.frames, "expected_samples": want,
            "true_peak_db": r.true_peak_db, "ceiling_db": sfx.TRUE_PEAK_DB, "dc": r.dc}


def validate_sound(manifest, payload, workdir: Path, *, config=None, params=None) -> dict:
    """The gate report (validation.json) of a sound; `preview` names audio.wav and waveform.png on success."""
    from editz.fx.render import settings
    from editz.fx.validation import parameter_samples
    cfg = settings(config)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    gates = {f"G{i}": {"passed": False, "status": "not-run", "reason": "prerequisite failed"} for i in range(11)}
    report = {"content_sha256": manifest.content_sha256, "passed": False, "gates": gates, "flags": [],
              "editz_version": __version__, "ffmpeg_version": None, "render_version": RENDER_VERSION,
              "synth_version": sfx.SYNTH_VERSION}

    def done():
        report["passed"] = all(g["passed"] for g in gates.values())
        (workdir / "validation.json").write_text(json.dumps(report, indent=2, allow_nan=False))
        return report

    try:
        manifest, patch, packaged = prepare_sound(manifest, payload)
        samples = parameter_samples(manifest, params)
        for values in samples:
            sfx.check_patch(patch, values, REFERENCE_BPM)
        gates["G0"] = {"passed": True, "samples": samples}
    except (ValueError, KeyError) as e:
        gates["G0"] = {"passed": False, "reason": str(e)[:2000]}
        return done()
    visual = {"passed": True, "status": "not-applicable", "reason": "a sound has no frames"}
    for g in ("G2", "G3", "G4", "G5", "G6"):
        gates[g] = dict(visual)
    gates["G10"] = ({"passed": True, "status": "package-baseline", "reason": "exact package-owned sound patch"}
                    if packaged else {"passed": True, "status": "not-applicable",
                                      "reason": "visual QA reviews frames; sounds are gated numerically (G8)"})
    results = {g: [] for g in ("G1", "G7", "G8", "G9")}
    seed = sfx.seed_for(manifest.content_sha256)
    for values in samples:
        try:
            t0 = time.perf_counter()
            r = sfx.render(patch, values, seed=seed, bpm=REFERENCE_BPM)
            elapsed = time.perf_counter() - t0
        except (ValueError, FloatingPointError) as e:
            for g in results:
                results[g].append({"passed": False, "reason": str(e)[:2000]})
            continue
        results["G1"].append({"passed": True, "elapsed_s": round(elapsed, 4)})
        again = sfx.render(patch, values, seed=seed, bpm=REFERENCE_BPM)
        a, b = (hashlib.sha256(x.samples.tobytes()).hexdigest() for x in (r, again))
        results["G7"].append({"passed": a == b, "first_sha256": a, "second_sha256": b})
        want = int(round(sfx.length_s(patch, values, REFERENCE_BPM) * sfx.SR))
        results["G8"].append(_g8(r, want))
        results["G9"].append({"passed": elapsed <= cfg.timeout_s, "elapsed_s": round(elapsed, 4),
                              "cap_s": cfg.timeout_s, "realtime_factor": round(elapsed / max(r.seconds, 1e-9), 4)})
    for g, values in results.items():
        gates[g] = {"passed": len(values) == len(samples) and all(v["passed"] for v in values), "samples": values}
    if all(gates[g]["passed"] for g in ("G0", "G1", "G7", "G8")):
        p = preview_sound(manifest, payload, workdir / "preview")
        report["preview"] = {"audio": str(p.wav), "waveform": str(p.waveform), "stats": p.stats}
    return done()
