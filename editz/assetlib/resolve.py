"""Deterministic layer selection and bounded, pinned dependency graphs."""
from dataclasses import replace

from editz.assetlib.models import parse_ref

DEPENDENCIES = {
    "effect": frozenset({"filter"}),
    "recipe": frozenset({"transition", "effect", "filter", "text-style", "sound", "graphic"}),
    "format": frozenset({"recipe", "transition", "effect", "filter", "text-style", "sound", "graphic"}),
}


def select_asset(library, assets, ref: str, kind: str | None = None):
    from editz.assetlib.store import LibraryError, _json
    parsed = parse_ref(ref)
    names = [a for a in assets if a.manifest.name == parsed.name]
    if kind is None and len({a.manifest.kind for a in names}) > 1:
        raise LibraryError(f"ambiguous asset name {parsed.name}; specify kind")
    matches = [a for a in names if a.manifest.version == parsed.version and
               (kind is None or a.manifest.kind == kind) and
               (not parsed.hash_prefix or a.manifest.content_sha256.startswith(parsed.hash_prefix))]
    if not matches:
        raise LibraryError(f"unknown asset reference {ref}")
    if parsed.hash_prefix:
        if len({a.manifest.content_sha256 for a in matches}) > 1:
            raise LibraryError(f"ambiguous hash prefix {ref}")
        return matches[0]  # _all orders project, global, builtin.
    if library.overlay:
        local = [a for a in matches if a.path.is_relative_to(library.overlay)]
        global_assets = [a for a in matches if not a.path.is_relative_to(library.overlay)]
        pins_path = library.overlay / "pins.json"
        pins = _json(pins_path) if pins_path.exists() else {}
        if not isinstance(pins, dict) or len(pins) > 5000:
            raise LibraryError("invalid project pins")
        for name, pin in pins.items():
            try:
                pinned = parse_ref(pin)
            except (ValueError, TypeError) as exc:
                raise LibraryError("invalid project pin reference") from exc
            if name != pinned.name or not pinned.hash_prefix:
                raise LibraryError("project pins must match their name and include a hash")
        if parsed.name in pins:
            pin = parse_ref(pins[parsed.name])
            selected = [a for a in local if a.manifest.version == pin.version and
                        a.manifest.content_sha256.startswith(pin.hash_prefix)]
            if pin.version == parsed.version:
                if len(selected) != 1:
                    raise LibraryError("project pin does not identify an overlay asset")
                return selected[0]
        if global_assets:
            return global_assets[0]
        return local[0]
    return matches[0]


def blocked_assets(assets, locked_dependencies=None):
    """Propagate unavailable dependencies without deleting immutable objects."""
    from editz.assetlib.store import AVAILABLE
    by_hash = {}
    for asset in assets:
        # Prefer the overlay's review of a duplicate hash.
        by_hash.setdefault(asset.ref, asset)
    cache = {}
    locked_dependencies = locked_dependencies or {}

    def available(asset):
        return asset.status in AVAILABLE or (asset.status == "deleted" and
               locked_dependencies.get(asset.ref) == asset.manifest.content_sha256)

    def issues(asset, chain=()):
        if asset.ref in chain or len(chain) > 4:
            return (asset.ref,)
        if asset.ref in cache:
            return cache[asset.ref]
        missing = []
        for ref in asset.manifest.requires:
            try:
                parsed = parse_ref(ref)
            except ValueError:
                missing.append(ref)
                continue
            found = [a for key, a in by_hash.items() if a.manifest.name == parsed.name and
                     a.manifest.version == parsed.version and parsed.hash_prefix and
                     a.manifest.content_sha256.startswith(parsed.hash_prefix)]
            if len(found) != 1 or not available(found[0]):
                missing.append(ref)
            elif found[0].manifest.kind not in DEPENDENCIES.get(asset.manifest.kind, ()):
                missing.append(ref)
            elif issues(found[0], (*chain, asset.ref)):
                missing.append(ref)
        cache[asset.ref] = tuple(sorted(set(missing)))
        return cache[asset.ref]

    return [replace(a, status="blocked-by", blocked_by=issues(a)) if a.status in AVAILABLE and issues(a)
            else a for a in assets]


def pin_dependencies(library, manifest):
    from editz.assetlib.store import LibraryError
    pinned = []
    allowed = DEPENDENCIES.get(manifest.kind, ())
    for ref in manifest.requires:
        asset = library._select(ref)
        if asset.manifest.kind not in allowed:
            raise LibraryError(f"{manifest.kind} cannot depend on {asset.manifest.kind}")
        pinned.append(asset.ref)

    def walk(ref, chain, depth):
        if depth > 4:
            raise LibraryError("asset dependency depth exceeds 4")
        asset = library._select(ref)
        identity = (asset.manifest.kind, asset.manifest.name)
        if identity in chain:
            raise LibraryError("asset dependency cycle")
        for dependency in asset.manifest.requires:
            walk(dependency, (*chain, identity), depth + 1)

    for ref in pinned:
        walk(ref, ((manifest.kind, manifest.name),), 1)
    return manifest.model_copy(update={"requires": pinned})
