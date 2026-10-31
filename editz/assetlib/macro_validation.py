"""G0/G8 for recipes and formats (spec §7): expand against the reference reel fixture, never render footage.

The reference reel is 12 synthetic clips of one 30 fps source (2 s each, 8 s apart in the source, so a recipe
can slip or re-time them) on a 120 BPM grid. A recipe is expanded at every parameter sample (default, min and
max of its numeric params) with its slots bound to clips 2, 3, ...; each expansion must keep the reel's frame
count and cut times and give a valid plan. A format is checked for structure: a reel cut to its section shares
and minimum clip counts must pass its order, share, count and length checks. Rendering gates (G1-G7, G9) and
visual QA (G10) do not apply: these kinds only make plan primitives, which have their own gates.
"""
import json
from types import SimpleNamespace

from editz import __version__
from editz.assetlib.models import resolve_params
from editz.assetlib.recipes import (Applied, FormatSpec, TimingEnv, check_format, check_macro, check_timing,
                                    expand_recipe, load_format, load_macro)

REFERENCE_FPS = 30
REFERENCE_BPM = 120.0
CLIPS = 12
CLIP_S = 2.0
NOT_RENDERED = {"passed": True, "status": "not-applicable",
                "reason": "timeline macro: makes plan primitives, which carry their own render gates"}


def reference_env() -> TimingEnv:
    from editz.agents.cuts import SourceInfo

    beats = tuple(i * 0.5 for i in range(400))
    return TimingEnv({"ref": SourceInfo(REFERENCE_FPS, 200 * REFERENCE_FPS)}, REFERENCE_BPM, beats, beats[::4],
                     beats[::16], (8.0,))


def reference_plan(durations: list[float] | None = None, cues: bool = False):
    """A plain plan on the reference source; clip k starts at 8 s * k + 4 s in the source."""
    from editz.edit import ReelPlan

    durations = durations or [CLIP_S] * CLIPS
    clips = [{"id": f"c{k + 1:02d}", "source": "ref", "in_s": 8.0 * k + 4.0, "out_s": 8.0 * k + 4.0 + d}
             for k, d in enumerate(durations)]
    data = {"version": 1, "fps": REFERENCE_FPS, "clips": clips, "music": {"track": "reference"}}
    if cues:
        data["fonts"] = {"display": "Display", "body": "Body"}
    return ReelPlan.model_validate_json(json.dumps(data))


def _report(manifest, g0: dict, g8: dict) -> dict:
    gates = {f"G{i}": dict(NOT_RENDERED) for i in range(11)}
    gates["G0"], gates["G8"] = g0, g8
    gates["G10"] = {"passed": True, "status": "not-applicable",
                    "reason": "no visual output; the plans it makes are reviewed at checkpoint 1"}
    passed = g0["passed"] and g8["passed"]
    return {"content_sha256": manifest.content_sha256, "passed": passed, "gates": gates, "flags": [],
            "editz_version": __version__, "ffmpeg_version": None, "render_version": "macro-v1"}


def _samples(manifest):
    from editz.fx.validation import parameter_samples
    return parameter_samples(manifest)


def validate_recipe(manifest, payload, params=None) -> dict:
    try:
        macro = load_macro(payload)
        check_macro(macro, manifest)
        resolve_params(manifest.params, params or {})
        samples = _samples(manifest)
    except (ValueError, KeyError) as exc:
        return _report(manifest, {"passed": False, "reason": str(exc)[:2000]}, {"passed": False, "status": "not-run"})
    env = reference_env()
    bind = {slot: f"c{k + 2:02d}" for k, slot in enumerate(macro.slots)}
    pinned = {ref.partition("#")[0]: ref for ref in manifest.requires}
    results = []
    for values in samples:
        plan = reference_plan(cues=any(op.op == "add_cue" for op in macro.ops))
        try:
            out = expand_recipe(plan.model_copy(deep=True), macro, bind, values, pinned, env, Applied(),
                                "recipe")
            problems = check_timing(plan, out, env)
            out.model_validate_json(out.model_dump_json())  # every plan invariant still holds
            results.append({"passed": not problems, "params": values, **({"reason": "; ".join(problems)}
                                                                          if problems else {})})
        except ValueError as exc:
            results.append({"passed": False, "params": values, "reason": str(exc)[:2000]})
    g8 = {"passed": all(r["passed"] for r in results), "samples": results,
          "fixture": f"{CLIPS} clips x {CLIP_S:g}s, {REFERENCE_BPM:g} BPM"}
    return _report(manifest, {"passed": True, "samples": samples}, g8)


def format_fixture(spec: FormatSpec):
    """A reel cut to the format: each section's minimum clip count, its share of a length the format fits."""
    from editz.assetlib.plan import SectionMark

    total = min(max(30.0, spec.fits.min_s), spec.fits.max_s)
    durations, marks = [], []
    for sec in spec.sections:
        n = sec.clips[0]
        first = len(durations) + 1
        durations += [round(sec.share * total / n * REFERENCE_FPS) / REFERENCE_FPS] * n
        marks.append(SectionMark(name=sec.name, first=f"c{first:02d}", last=f"c{len(durations):02d}"))
    return reference_plan(durations), marks


def validate_format(manifest, payload) -> dict:
    try:
        spec = load_format(payload)
        if manifest.params:
            raise ValueError("formats have no params")
        plan, marks = format_fixture(spec)
    except (ValueError, KeyError) as exc:
        return _report(manifest, {"passed": False, "reason": str(exc)[:2000]}, {"passed": False, "status": "not-run"})
    structural = [s.model_copy(update={"require": [], "transitions": [], "transitions_any": [], "recipes_any": [],
                                       "on_drop": False, "music_end": None}) for s in spec.sections]
    problems, report = check_format(plan, spec.model_copy(update={"sections": structural}), reference_env(), {},
                                    marks)
    g8 = {"passed": not problems, "sections": report, **({"reason": "; ".join(problems)} if problems else {})}
    return _report(manifest, {"passed": True}, g8)


def validate_macro_asset(manifest, payload, params=None) -> dict:
    if manifest.kind == "recipe":
        return validate_recipe(manifest, payload, params)
    if manifest.kind == "format":
        return validate_format(manifest, payload)
    raise ValueError(f"{manifest.kind} is not a timeline macro")


def preview_recipe(plan, macro, manifest, bind, params, env) -> dict:
    """recipe_expand_preview: the plan diff a recipe would make on a plan (no files, no renders)."""
    pinned = {ref.partition("#")[0]: ref for ref in manifest.requires}
    values = resolve_params(manifest.params, params)
    applied = Applied()
    before = plan.model_copy(deep=True)
    after = expand_recipe(plan.model_copy(deep=True), macro, bind, values, pinned, env, applied, "recipe")
    problems = check_timing(before, after, env) if env is not None else []
    a, b = before.model_dump(mode="json"), after.model_dump(mode="json")
    diff = []
    for x, y in zip(a["clips"], b["clips"]):
        for key in sorted(set(x) | set(y)):
            if x.get(key) != y.get(key):
                diff.append({"path": f"clips.{x['id']}.{key}", "before": x.get(key), "after": y.get(key)})
    for key in ("cues", "graphics"):
        if a[key] != b[key]:
            diff.append({"path": key, "added": b[key][len(a[key]):]})
    if a["music"]["duck"] != b["music"]["duck"]:
        diff.append({"path": "music.duck", "added": b["music"]["duck"][len(a["music"]["duck"]):]})
    span = None
    if env is not None:
        timings = {t.clip_id: t for t in env.timings(after)}
        bound = [timings[c] for c in bind.values()]
        span = {"start_s": round(min(t.start_s for t in bound), 4), "end_s": round(max(t.end_s for t in bound), 4)}
    return {"ok": not problems, "problems": problems, "diff": diff, "ops": applied.ops,
            "deferred": applied.deferred, "span": span}


def as_asset(manifest, payload):
    """A stand-in StoredAsset for drafts (expand_plan reads only manifest and payload())."""
    return SimpleNamespace(manifest=manifest, ref=f"{manifest.name}@{manifest.version}#{manifest.content_sha256}",
                           payload=lambda: payload)
