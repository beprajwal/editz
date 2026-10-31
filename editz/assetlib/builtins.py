"""Package-owned asset descriptors: the existing native rendering primitives, and the seeded synth sounds
(editz/sounds/<name>.json: manifest fields + patch, v0.9 #91)."""
import json
from datetime import UTC, datetime
from functools import cache
from importlib import resources

from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import Constraints, CostEstimate, Manifest, ParamSpec, Provenance, parse_ref, resolve_params
from editz.assetlib.plan import AssetUse

from editz.assetlib.seeds import FORMATS, RECIPES

TRANSITIONS = ("cut", "dissolve", "slide", "zoom", "blur", "whip")
EFFECTS = ("push-in", "vignette-pulse", "flash", "glow", "grain")


@cache
def _sound_specs() -> dict[str, dict]:
    folder = resources.files("editz") / "sounds"
    return {p.name.removesuffix(".json"): json.loads(p.read_text()) for p in sorted(folder.iterdir(), key=lambda p: p.name)
            if p.name.endswith(".json")}


SOUNDS = tuple(_sound_specs())
NATIVE_NAMES = frozenset((*TRANSITIONS, *EFFECTS, *SOUNDS))  # package seeds without dependencies
MACRO_NAMES = frozenset((*RECIPES, *FORMATS))
TEXT_STYLES = tuple(f"text-{name}" for name in ("pop", "slide", "fade", "typewriter", "words", "bounce", "mask"))
BUILTIN_NAMES = NATIVE_NAMES | MACRO_NAMES | frozenset(TEXT_STYLES)


def _sound_asset(name: str) -> tuple[Manifest, dict[str, bytes]]:
    spec = _sound_specs()[name]
    payload = {"patch.json": canonical_json(spec["patch"])}
    manifest = Manifest(
        schema_version=1, kind="sound", name=name, version=1, tier=1, engine="synth", title=spec["title"],
        description=spec["description"], tags=spec["tags"], moods=spec["moods"],
        params={k: ParamSpec.model_validate(v) for k, v in spec["params"].items()},
        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=0.),
        content_sha256="0" * 64, created=datetime(2026, 10, 31, tzinfo=UTC), provenance=Provenance(origin="builtin"))
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def _macro_asset(name: str) -> tuple[Manifest, dict[str, bytes]]:
    """A seeded recipe or format; its requires are pinned to the packaged built-ins' hashes."""
    kind = "recipe" if name in RECIPES else "format"
    seed = (RECIPES if kind == "recipe" else FORMATS)[name]
    requires = []
    for ref in seed.get("requires", []):
        parsed = parse_ref(ref)
        requires.append(f"{parsed.name}@{parsed.version}#{builtin_asset(parsed.name)[0].content_sha256}")
    payload = {"macro.json" if kind == "recipe" else "format.json":
               canonical_json(seed["macro"] if kind == "recipe" else seed["format"])}
    manifest = Manifest(
        schema_version=1, kind=kind, name=name, version=1, tier=1, engine="macro" if kind == "recipe" else "format",
        title=seed["title"], description=seed["description"], tags=seed.get("tags", []),
        moods=seed.get("moods", []), params={k: ParamSpec.model_validate(v) for k, v in seed.get("params", {}).items()},
        requires=requires, constraints=Constraints(needs_beats=kind == "recipe"),
        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=0.), content_sha256="0" * 64,
        created=datetime(2026, 10, 31, tzinfo=UTC), provenance=Provenance(origin="builtin"),
    )
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def _text_style_asset(name: str) -> tuple[Manifest, dict[str, bytes]]:
    """A native kinetic text preset (#38) as a text-style asset; it lowers to CueStyle.animation unchanged."""
    primitive = name.removeprefix("text-")
    payload = {"builtin.json": canonical_json({"primitive": primitive})}
    manifest = Manifest(
        schema_version=1, kind="text-style", name=name, version=1, tier=1, engine="builtin",
        title=f"Text {primitive}", description=f"The existing editz '{primitive}' text animation, rendered natively.",
        tags=["text", primitive], cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=0.),
        content_sha256="0" * 64, created=datetime(2026, 10, 31, tzinfo=UTC), provenance=Provenance(origin="builtin"),
    )
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def builtin_asset(name: str) -> tuple[Manifest, dict[str, bytes]]:
    if name not in BUILTIN_NAMES:
        raise ValueError(f"unknown built-in asset {name!r}")
    if name in SOUNDS:
        return _sound_asset(name)
    if name in MACRO_NAMES:
        return _macro_asset(name)
    if name in TEXT_STYLES:
        return _text_style_asset(name)
    kind = "transition" if name in TRANSITIONS else "effect"
    params = {}
    if name in ("slide", "whip"):
        params["direction"] = ParamSpec(type="enum", default="left", choices=(
            ["left", "right"] if name == "whip" else ["left", "right", "up", "down"]))
    if name == "push-in":
        params["strength"] = ParamSpec(type="number", default=.1, min=0., max=.3, unit="share")
    elif name == "glow":
        params["strength"] = ParamSpec(type="number", default=.2, min=0., max=.6, unit="share")
    elif name == "grain":
        params["strength"] = ParamSpec(type="int", default=10, min=0, max=30)
    payload = {"builtin.json": canonical_json({"primitive": name})}
    manifest = Manifest(
        schema_version=1, kind=kind, name=name, version=1, tier=1, engine="builtin",
        title=name.replace("-", " ").title(),
        description=f"The existing editz {name} {kind}, with unchanged native rendering.",
        tags=[name], params=params,
        constraints=Constraints(same_source=name == "whip", needs_beats=name == "vignette-pulse",
                                **({"min_frames": 2, "max_frames": 30} if kind == "transition" and name != "cut" else {})),
        cost=CostEstimate(cost_class=2 if name in ("blur", "glow", "whip") else 1,
                          est_ms_per_frame_1080=2. if name in ("blur", "glow", "whip") else .5),
        content_sha256="0" * 64, created=datetime(2026, 10, 20, tzinfo=UTC),
        provenance=Provenance(origin="builtin"),
    )
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def builtin_params(use: AssetUse, kind: str) -> tuple[str, dict]:
    ref = parse_ref(use.ref)
    manifest, _ = builtin_asset(ref.name)
    if ref.version != 1 or (ref.hash_prefix and not manifest.content_sha256.startswith(ref.hash_prefix)):
        raise ValueError(f"{use.ref}: does not match the packaged built-in")
    if manifest.kind != kind:
        raise ValueError(f"{use.ref}: expected a {kind}")
    if use.keyframes:
        raise ValueError(f"{use.ref}: this native primitive has no keyframed parameters")
    return ref.name, resolve_params(manifest.params, use.params)


def native_transition(use: AssetUse):
    from editz.edit import Transition

    name, params = builtin_params(use, "transition")
    return Transition(type=name, direction=params.get("direction", "left"))


def native_effect(use: AssetUse):
    from editz.edit import Effects

    name, params = builtin_params(use, "effect")
    field = name.replace("-", "_")
    value = params.get("strength", True)
    return Effects(**{field: value})


def get_or_seed(library, ref: str, **kwargs):
    """First use verifies a packaged primitive; reviews always take precedence."""
    from editz.assetlib.store import LibraryError
    try:
        return library.get(ref, **kwargs)
    except LibraryError:
        parsed = parse_ref(ref)
        if parsed.name not in BUILTIN_NAMES or parsed.version != 1:
            raise
        manifest, _ = builtin_asset(parsed.name)
        if parsed.hash_prefix and not manifest.content_sha256.startswith(parsed.hash_prefix):
            raise
        # Never reinterpret rejection, deletion, corruption or a bad pin as absence.
        if any(a.manifest.name == parsed.name for a in library.list(status="all")):
            raise
        for dependency in manifest.requires:
            get_or_seed(library, dependency)
        library.seed_builtin(parsed.name)
        return library.get(ref, **kwargs)


def shared(library):
    """The global library behind a project overlay: package seeds belong there, offered to every project."""
    from editz.assetlib.store import Library
    if getattr(library, "overlay", None) is None:
        return library
    return Library(library.root, builtin_root=library.builtin_root, max_bytes=library.max_bytes)


def seed_macros(library) -> list[str]:
    """Seed packaged recipes and formats (and the built-ins they use) so discovery offers them; idempotent.
    A seed whose dependencies cannot be verified on this machine is skipped, never half-published."""
    from editz.assetlib.store import LibraryError
    library = shared(library)
    seeded = []
    for name in sorted(MACRO_NAMES):
        try:
            seeded.append(get_or_seed(library, f"{name}@1").ref)
        except (LibraryError, ValueError, OSError):
            continue
    return seeded
