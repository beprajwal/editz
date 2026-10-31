"""Resolve asset identity and native primitives while retaining the authored edit."""
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from editz.assetlib.models import AssetRef, Sha256, STRICT, parse_ref, resolve_params
from editz.assetlib.plan import AssetUse, asset_uses, macro_uses
from editz.edit import ReelPlan


class AssetLock(BaseModel):
    model_config = STRICT

    version: Literal[1] = 1
    assets: Annotated[dict[AssetRef, Sha256], Field(max_length=2048)] = {}
    dependencies: Annotated[dict[AssetRef, Sha256], Field(max_length=4096)] = {}


@dataclass
class Expansion:
    plan: ReelPlan
    lock: AssetLock
    assets: dict[str, object] = field(default_factory=dict)
    uses: dict[str, AssetUse] = field(default_factory=dict)
    provenance: list[dict] = field(default_factory=list)
    ops: list[dict] = field(default_factory=list)  # recipe ops, in order (editz.assetlib.recipes.Applied)
    deferred: list[dict] = field(default_factory=list)  # ops this editz cannot place yet (e.g. sfx)
    format: dict | None = None  # {"ref", "sections": [...]} when the plan follows a format

    def record(self) -> dict:
        """expansion.json: which use resolved to what, and which recipe op changed which clip field."""
        out = {"version": 1, "uses": self.provenance}
        if self.ops or self.deferred:
            out["ops"] = self.ops
            out["deferred"] = self.deferred
        if self.format is not None:
            out["format"] = self.format
        return out


def has_assets(plan: ReelPlan) -> bool:
    return bool(list(asset_uses(plan)) or list(macro_uses(plan)) or plan.asset_requests or
                (plan.look and "@" in plan.look) or any("@" in g.template for g in plan.graphics) or
                any("@" in style.animation for style in plan.styles.values()))


def with_auto_sfx(plan: ReelPlan, auto_sfx: str = "off", drops=()) -> ReelPlan:
    """The plan plus the auto-sfx pass's cues (editz.sfxcue.auto_cues), after its authored ones."""
    from editz.sfxcue import auto_cues
    extra = auto_cues(plan, auto_sfx, drops)
    return plan.model_copy(update={"sfx": [*plan.sfx, *extra]}) if extra else plan


def expand_plan(plan: ReelPlan, library, lock: AssetLock | None = None,
                outcomes: dict[str, str] | None = None, *, use_fallbacks: bool = False,
                auto_sfx: str = "off", drops=(), env=None, patches=()) -> Expansion:
    """Pin an edit without changing it. Existing locks may read pinned tombstones. `auto_sfx` ([sfx] auto) adds the
    automatic sound cues to the expanded plan; `drops` are the music's drops (track seconds) for its impacts.

    Recipes are expanded into primitives first (in plan order), then every use is pinned, then the format is
    checked on the result. `env` (recipes.TimingEnv: probe + beat grid) is needed by timing ops and checks;
    without it, set_speed is refused and duration checks are skipped. Raises recipes.ExpansionError (a
    ValueError) listing every recipe-timing and format problem."""
    from editz.assetlib.builtins import get_or_seed, native_effect, native_transition
    from editz.assetlib.recipes import (Applied, ExpansionError, check_format, check_macro, check_timing,
                                        expand_recipe, load_format, load_macro, recipe_bindings)

    previous = lock or AssetLock()
    result = Expansion(plan.model_copy(deep=True), AssetLock())
    requests = {r.id: r for r in plan.asset_requests}
    outcomes = outcomes or {}
    deps_seen: set[str] = set()

    def dependencies(manifest, depth=0):
        if depth > 4:
            raise ValueError("asset dependency depth exceeds 4")
        for ref in manifest.requires:
            parsed = parse_ref(ref)
            if parsed.hash_prefix is None or len(parsed.hash_prefix) != 64:
                raise ValueError(f"dependency {ref} is not pinned to a full hash")
            if ref in deps_seen:
                continue
            deps_seen.add(ref)
            old = previous.dependencies.get(ref)
            if old and old != parsed.hash_prefix:
                raise ValueError(f"dependency {ref} disagrees with its lock hash")
            asset = library.get(ref, allow_deleted=old is not None,
                                **({"locked_dependencies": previous.dependencies} if old else {}))
            result.lock.dependencies[ref] = asset.manifest.content_sha256
            dependencies(asset.manifest, depth + 1)

    def resolve(kind, use, where):
        original = use.ref
        fallback = False
        ref = original
        if ref.startswith("new:"):
            rid = ref[4:]
            request = requests[rid]
            ref = outcomes.get(rid)
            if ref is None:
                if not use_fallbacks:
                    raise ValueError(f"unresolved asset placeholder new:{rid}")
                ref, fallback = request.fallback_ref, True
        parsed = parse_ref(ref)
        old_hash = previous.assets.get(ref)
        # Read-only consumers may pass the expanded full ref back through the
        # resolver. Its original authored alias still holds the lock entry.
        if old_hash is None and parsed.hash_prefix and len(parsed.hash_prefix) == 64:
            if parsed.hash_prefix in previous.assets.values():
                old_hash = parsed.hash_prefix
        if old_hash and parsed.hash_prefix and not old_hash.startswith(parsed.hash_prefix):
            raise ValueError(f"{ref} disagrees with its lock hash")
        resolved = f"{parsed.name}@{parsed.version}"
        query = f"{resolved}#{old_hash or parsed.hash_prefix}" if old_hash or parsed.hash_prefix else resolved
        asset = get_or_seed(library, query, allow_deleted=old_hash is not None,
                            **({"locked_dependencies": previous.dependencies} if old_hash else {}))
        manifest = asset.manifest
        if manifest.kind != kind:
            raise ValueError(f"{where}: asset kind {manifest.kind} is not {kind}")
        if old_hash and manifest.content_sha256 != old_hash:
            raise ValueError(f"{where}: asset content differs from lock hash")
        values = resolve_params(manifest.params, use.params)
        for keyframe in use.keyframes:
            resolve_params(manifest.params, keyframe.params)
            for key in keyframe.params:
                spec = manifest.params[key]
                if not spec.animatable or spec.type not in ("number", "int"):
                    raise ValueError(f"{where}: {key} is not an animatable numeric parameter")
        pinned = f"{resolved}#{manifest.content_sha256}"
        result.lock.assets[ref] = manifest.content_sha256
        result.assets[where] = asset
        result.provenance.append({"location": where, "requested": original, "ref": pinned, "fallback": fallback})
        dependencies(manifest)
        use.ref, use.params = pinned, values
        result.uses[where] = use.model_copy(deep=True)
        return asset

    authored = plan.model_copy(deep=True)
    macros = {where: resolve(kind, use, where) for kind, use, where in macro_uses(result.plan)}
    applied = Applied()
    for recipe in result.plan.recipes:
        asset = macros[f"recipe:{recipe.id}"]
        macro = load_macro(asset.payload())
        check_macro(macro, asset.manifest)
        pinned = {ref.partition("#")[0]: ref for ref in asset.manifest.requires}
        result.plan = expand_recipe(result.plan, macro, recipe.bind, recipe.recipe.params, pinned, env, applied,
                                    f"recipe {recipe.id}")
    # dynamic roles' additions (spec §9.1), after the recipes; a patch that doesn't apply is dropped whole
    from editz.assetlib.roles import apply_patch
    for patch in patches:
        try:
            result.plan = apply_patch(result.plan, patch["ops"], applied, patch["source"])
        except ValueError as e:
            applied.deferred.append({"source": patch["source"], "dropped": str(e)[:500]})
    result.ops, result.deferred = applied.ops, applied.deferred
    # auto-sfx runs on the recipe-expanded edit, so a recipe's ramps and transitions get their sounds too
    expanded = result.plan
    automatic = with_auto_sfx(expanded, auto_sfx, drops)
    if len(automatic.sfx) > len(expanded.sfx):  # an automatic sound the owner rejected is left out, never an error
        from editz.assetlib.store import LibraryError
        usable = []
        for cue in automatic.sfx[len(expanded.sfx):]:
            try:
                get_or_seed(library, cue.sound.ref)
                usable.append(cue)
            except LibraryError:
                pass
        result.plan = expanded.model_copy(update={"sfx": [*expanded.sfx, *usable]})
    for kind, use, where in asset_uses(result.plan):
        resolve(kind, use, where)
    if result.plan.look and "@" in result.plan.look:
        use = AssetUse(ref=result.plan.look)
        resolve("look", use, "look")
        result.plan.look = use.ref
    for i, graphic in enumerate(result.plan.graphics):
        if "@" in graphic.template:
            use = AssetUse(ref=graphic.template)
            resolve("graphic", use, f"graphic:{i}")
            graphic.template = use.ref
    for name, style in result.plan.styles.items():
        if "@" in style.animation:
            use = AssetUse(ref=style.animation)
            asset = resolve("text-style", use, f"style:{name}")
            if asset.manifest.engine == "builtin":  # a native preset: lower to its literal (#38 rendering)
                import json as _json
                result.plan.styles[name] = style.model_copy(update={
                    "animation": _json.loads(asset.payload()["builtin.json"])["primitive"]})
                continue
            from editz.assetlib.textstyle import load_spec
            spec = load_spec(asset.payload())
            # the style's own CueStyle fields fill what the plan leaves at its defaults
            fill = {k: getattr(spec, k) for k in ("size", "weight") if getattr(spec, k) is not None
                    and getattr(style, k) is None}
            if spec.preset is not None and style.preset == "auto":
                fill["preset"] = spec.preset
            result.plan.styles[name] = style.model_copy(update={"animation": use.ref, **fill})

    for clip in result.plan.clips:
        tr = clip.transition
        if tr is not None and tr.asset is not None:
            asset = result.assets[f"clip:{clip.id}:transition"]
            base = None
            if asset.manifest.engine == "graph":
                from editz.assetlib.rendering import _json
                from editz.fx.graph import validate_graph
                base = validate_graph(_json(asset.payload(), "graph.json"), "transition",
                                      asset.manifest.params).base
            if tr.base is not None and tr.base != base:
                raise ValueError(f"clip {clip.id}: transition base disagrees with its verified graph")
            tr.base = base
            if asset.manifest.engine == "builtin":
                native = native_transition(tr.asset)
                clip.transition = native.model_copy(update={"frames": tr.frames, "beats": tr.beats})
        if clip.effects is not None:
            stack = []
            for i, use in enumerate(clip.effects.stack):
                asset = result.assets[f"clip:{clip.id}:effect:{i}"]
                if asset.manifest.engine == "builtin" and asset.manifest.name == "push-in":
                    if clip.effects.push_in:
                        raise ValueError(f"clip {clip.id} has competing push-in definitions")
                    clip.effects.push_in = native_effect(use).push_in
                else:
                    stack.append(use)
            clip.effects.stack = stack
    result.plan.asset_requests = []
    problems = []
    if env is not None and authored.recipes:
        problems += check_timing(authored, result.plan, env)
    if result.plan.format is not None:
        spec = load_format(macros["format"].payload())
        found, report = check_format(result.plan, spec, env, recipe_bindings(authored), authored.sections)
        problems += found
        result.format = {"ref": result.plan.format.ref, "sections": report}
    # The expanded plan holds only primitives; what recipes and the format did is in expansion.json.
    result.plan.recipes, result.plan.format, result.plan.sections = [], None, []
    if problems:
        raise ExpansionError(problems)
    # Re-run existing invariants after lowering (e.g. a whip may only join one source).
    result.plan = ReelPlan.model_validate_json(result.plan.model_dump_json())
    return result


def music_drops(plan: ReelPlan, cfg) -> list[float]:
    """The plan track's drops (track seconds, from the cached beat analysis); none when it can't be read: the
    auto-sfx impacts then wait until the track is there."""
    from editz.beats import BeatsError, beats_for
    from editz.config import music_root
    from editz.music import MusicError, cache_dir, resolve_plan_track
    try:
        track = resolve_plan_track(music_root(cfg), plan.music.track)
        return list(beats_for(track, cache_dir(music_root(cfg)), backend=cfg.music.beat_backend).drops)
    except (MusicError, BeatsError, OSError, ValueError):
        return []
def timing_env(project, cfg, plan: ReelPlan):
    """The probe and beat grid expansion reads, or None when the plan has no recipe or format."""
    if not plan.recipes and plan.format is None:
        return None
    from editz.agents.cuts import SourceInfo
    from editz.assetlib.recipes import TimingEnv
    from editz.beats import beats_for
    from editz.config import music_root
    from editz.music import cache_dir, resolve_plan_track
    from editz.probe import load_probe

    probe = load_probe(project)
    sources = {sid: SourceInfo(p.fps, p.frame_count) for sid, p in probe.sources.items() if p.ok and p.fps > 0}
    info = beats_for(resolve_plan_track(music_root(cfg), plan.music.track), cache_dir(music_root(cfg)),
                     backend=cfg.music.beat_backend)
    return TimingEnv.from_beats(info, sources, cfg.compose)


def expand_project(project, reel: int, cfg, *, plan: ReelPlan | None = None,
                   outcomes: dict[str, str] | None = None, use_fallbacks: bool = False,
                   save: bool = True) -> Expansion:
    from editz.assetlib.store import Library
    from editz.config import library_root
    from editz.edit import load_model, load_plan
    from editz.fsutil import write_json
    from editz.reel import reel_dir

    folder = reel_dir(project, reel)
    plan = plan or load_plan(folder / "plan.json")
    auto_sfx = cfg.sfx.auto if hasattr(cfg, "sfx") else "off"
    drops = music_drops(plan, cfg) if auto_sfx != "off" else ()
    from editz.assetlib.roles import saved_patches
    patches = saved_patches(folder, plan)
    if not patches and not has_assets(with_auto_sfx(plan, auto_sfx, drops)):
        result = Expansion(plan, AssetLock())
        if save and any((folder / name).exists() for name in (
                "assets.lock.json", "plan.expanded.json", "expansion.json")):
            write_json(folder / "assets.lock.json", result.lock.model_dump(mode="json"))
            write_json(folder / "plan.expanded.json", plan.model_dump(mode="json"))
            write_json(folder / "expansion.json", Expansion(plan, AssetLock()).record())
        return result
    lock_path = folder / "assets.lock.json"
    if lock_path.is_symlink() or (lock_path.exists() and lock_path.stat().st_size > 1024 * 1024):
        raise ValueError("unsafe or oversized asset lockfile")
    lock = load_model(lock_path, AssetLock, "asset lock") if lock_path.exists() else None
    if outcomes is None and plan.asset_requests:
        from editz.agents.crafter import request_key
        from editz.assetlib.store import _json
        outcome_path = folder / "asset-outcomes.json"
        if outcome_path.exists():
            saved = _json(outcome_path, 1024 * 1024)
            if saved.get("version") != 1 or saved.get("request_key") != request_key(plan):
                raise ValueError("asset outcomes are stale; resume the Crafter stage")
            outcomes = saved.get("outcomes")
            if not isinstance(outcomes, dict) or set(outcomes) != {r.id for r in plan.asset_requests}:
                raise ValueError("asset outcomes do not cover the authored requests")
            for ref in outcomes.values():
                parse_ref(ref)
    lib = Library(library_root(cfg), overlay=project.root / "library", max_bytes=cfg.library.max_bytes)
    if cfg.fx.enabled:
        from editz.tier2 import sandbox
        lib.tier2_available = sandbox.tier2_status(cfg.fx).available
    expanded = expand_plan(plan, lib, lock, outcomes, use_fallbacks=use_fallbacks, auto_sfx=auto_sfx, drops=drops,
                           env=timing_env(project, cfg, plan), patches=patches)
    if save:
        write_json(lock_path, expanded.lock.model_dump(mode="json"))
        write_json(folder / "plan.expanded.json", expanded.plan.model_dump(mode="json"))
        write_json(folder / "expansion.json", expanded.record())
    return expanded
