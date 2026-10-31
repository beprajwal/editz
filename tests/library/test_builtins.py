import pytest

from editz import effects
from editz.assetlib.builtins import BUILTIN_NAMES, NATIVE_NAMES, builtin_asset, native_effect, native_transition
from editz.assetlib.canonical import verify_content
from editz.assetlib.plan import AssetUse
from editz.edit import Effects


def test_all_builtins_are_stable_and_verified():
    assert len(NATIVE_NAMES) == 28 and NATIVE_NAMES <= BUILTIN_NAMES  # 6 transitions, 5 effects, 10 sounds, 7 text
    for name in BUILTIN_NAMES:
        manifest, payload = builtin_asset(name)
        verify_content(manifest, payload)
        assert (manifest, payload) == builtin_asset(name)
        assert manifest.provenance.origin == "builtin"


@pytest.mark.parametrize("name", ["cut", "dissolve", "slide", "zoom", "blur", "whip"])
def test_native_transition_identity(name):
    got = native_transition(AssetUse(ref=f"{name}@1"))
    assert got.type == name and got.asset is None


@pytest.mark.parametrize(("name", "params", "expected"), [
    ("push-in", {"strength": .12}, Effects(push_in=.12)),
    ("vignette-pulse", {}, Effects(vignette_pulse=True)),
    ("flash", {}, Effects(flash=True)),
    ("glow", {"strength": .3}, Effects(glow=.3)),
    ("grain", {"strength": 12}, Effects(grain=12)),
])
def test_effect_graphs_are_identical(name, params, expected):
    native = native_effect(AssetUse(ref=f"{name}@1", params=params))
    args = (2, 1.25, [0., 1., 2.], 120., 1080, "ride/reel-1/c2")
    assert effects.chain(native, *args) == effects.chain(expected, *args)
    assert native == expected


@pytest.mark.parametrize("ref,params", [
    ("grain@1", {"strength": 31}), ("glow@1", {"strength": .7}),
    ("unknown@1", {}), ("glow@2", {}), ("glow@1#" + "f" * 64, {}),
])
def test_native_adapters_reject_untrusted_uses(ref, params):
    with pytest.raises(ValueError):
        native_effect(AssetUse(ref=ref, params=params))
