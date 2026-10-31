"""Package-owned recipes and formats (spec §8.1, §16 v0.8): seeded into the library like the native built-ins.

Each entry is the manifest's descriptive fields plus its payload. `requires` names packaged built-ins by
name@version; builtins.builtin_asset pins them to their content hash, so a seed's identity never drifts.
"""

FORMATS: dict[str, dict] = {
    "hook-build-peak-outro": {
        "title": "Hook, build, peak, outro",
        "description": "The classic short: a fast hook on a downbeat, a build that ramps into the drop, a peak of "
                       "quick cuts on the drop, and a short outro that ends on a phrase.",
        "tags": ["hook", "build", "peak", "drop", "classic"], "moods": ["energetic", "adventurous"],
        "format": {
            "sections": [
                {"name": "hook", "share": 0.12, "clips": [1, 2], "require": ["cue:hook"],
                 "transitions": ["cut", "whip"], "doc": "The strongest moving moment, over by 2.5 s."},
                {"name": "build", "share": 0.38, "clips": [2, 6],
                 "doc": "Rising action; a speed-ramp reveal suits its last clip."},
                {"name": "peak", "share": 0.35, "clips": [2, 8], "on_drop": True,
                 "doc": "Quick cuts on the drop; whips or asset transitions."},
                {"name": "outro", "share": 0.15, "clips": [1, 2], "require": ["cue:cta"], "music_end": "phrase",
                 "doc": "A calm closing view that ends on a phrase."}],
            "fits": {"min_s": 15, "max_s": 60, "moods": ["energetic", "adventurous"]}},
    },
    "pov-story": {
        "title": "POV story",
        "description": "A first-person journey: set off, ride through a few changing views in order, arrive. "
                       "Mostly hard cuts and smooth whips; time flows forwards.",
        "tags": ["pov", "story", "journey", "ride"], "moods": ["adventurous", "calm", "cinematic"],
        "format": {
            "sections": [
                {"name": "set-off", "share": 0.2, "clips": [1, 3], "doc": "Leaving: forward POV, first motion."},
                {"name": "journey", "share": 0.6, "clips": [3, 10], "transitions": ["cut", "whip", "dissolve",
                                                                                     "asset"],
                 "doc": "Changing views in time order: forward, side scenery, a look up."},
                {"name": "arrival", "share": 0.2, "clips": [1, 3], "music_end": "phrase",
                 "doc": "Slowing down; a wide final view."}],
            "fits": {"min_s": 15, "max_s": 90, "moods": ["adventurous", "calm", "cinematic"]}},
    },
    "before-after": {
        "title": "Before / after",
        "description": "Two halves around one switch: a quiet before, a single strong transition, and an after "
                       "that pays it off (light change, a place, a speed).",
        "tags": ["before-after", "contrast", "switch", "reveal"], "moods": ["playful", "cinematic"],
        "format": {
            "sections": [
                {"name": "before", "share": 0.45, "clips": [1, 4], "transitions": ["cut", "dissolve"],
                 "doc": "The setup."},
                {"name": "switch", "share": 0.1, "clips": [1, 1],
                 "transitions_any": ["whip", "zoom", "slide", "asset"],
                 "doc": "One clip entered by the reel's only strong transition."},
                {"name": "after", "share": 0.45, "clips": [1, 4], "transitions": ["cut", "dissolve"],
                 "doc": "The payoff."}],
            "fits": {"min_s": 8, "max_s": 45, "moods": ["playful", "cinematic"]}},
    },
    "countdown": {
        "title": "Countdown",
        "description": "Three equal beats counting down to a reveal: each step one or two clips of rising "
                       "energy, then the best moment.",
        "tags": ["countdown", "list", "reveal", "steps"], "moods": ["energetic", "playful"],
        "format": {
            "sections": [
                {"name": "intro", "share": 0.1, "clips": [1, 1], "doc": "What is coming."},
                {"name": "three", "share": 0.22, "clips": [1, 2]},
                {"name": "two", "share": 0.22, "clips": [1, 2]},
                {"name": "one", "share": 0.22, "clips": [1, 2]},
                {"name": "reveal", "share": 0.24, "clips": [1, 3], "on_drop": True,
                 "doc": "The best moment, on the drop."}],
            "fits": {"min_s": 10, "max_s": 60, "moods": ["energetic", "playful"]}},
    },
}

RECIPES: dict[str, dict] = {
    "speed-ramp-reveal": {
        "title": "Speed-ramp reveal",
        "description": "The first part of a clip plays slowly, then it rushes to the cut with a slow optical push: "
                       "a reveal that lands on the beat. The cut does not move.",
        "tags": ["ramp", "speed", "reveal", "slow-motion"], "moods": ["energetic", "cinematic"],
        "params": {
            "share": {"type": "number", "default": 0.4, "min": 0.2, "max": 0.6, "unit": "share",
                      "doc": "share of the clip's reel time played slowly"},
            "slow": {"type": "number", "default": 0.5, "min": 0.3, "max": 0.7, "doc": "the slow speed"},
            "fast": {"type": "number", "default": 1.6, "min": 1.2, "max": 2.0, "doc": "the speed into the cut"},
            "push": {"type": "number", "default": 0.06, "min": 0.0, "max": 0.15, "unit": "share"}},
        "macro": {"slots": ["a"], "ops": [
            {"op": "set_speed", "slot": "a", "segments": [
                {"from": "in", "to": "in + share*dur*slow", "speed": "slow"},
                {"from": "in + share*dur*slow", "to": "out", "speed": "fast"}]},
            {"op": "set_camera_hint", "slot": "a", "push_in": "push"}]},
    },
    "match-cut-on-lean": {
        "title": "Match cut on a lean",
        "description": "Two moments of one ride joined by a quick whip while the horizon leans into the turn and "
                       "levels out after it: the lean carries the eye across the cut.",
        "tags": ["match-cut", "lean", "whip", "turn", "ride"], "moods": ["energetic", "adventurous"],
        "params": {
            "direction": {"type": "enum", "default": "right", "choices": ["left", "right"],
                          "doc": "the whip's direction (the way the rider turns)"},
            "lean": {"type": "number", "default": 10, "min": 4, "max": 20, "unit": "deg",
                     "doc": "horizon roll into the cut"},
            "beats": {"type": "number", "default": 0.25, "min": 0.125, "max": 0.5, "unit": "beats"}},
        "requires": ["whip@1"],
        "macro": {"slots": ["a", "b"], "ops": [
            {"op": "set_camera_hint", "slot": "a", "roll": "lean"},
            {"op": "set_camera_hint", "slot": "b", "roll": "-lean/2"},
            {"op": "set_transition", "into_slot": "b", "use": {"ref": "whip@1", "params": {"direction": "$direction"}},
             "beats": "beats"}]},
    },
    "tiny-planet-intro": {
        "title": "Tiny-planet intro",
        "description": "Open the reel on a little planet of the scene that unrolls into the clip's own view. "
                       "Bind the first clip; best on a wide, open moment.",
        "tags": ["tiny-planet", "intro", "hook", "360", "reveal"], "moods": ["playful", "cinematic", "adventurous"],
        "params": {
            "hold": {"type": "number", "default": 0.4, "min": 0.0, "max": 1.5, "unit": "s",
                     "doc": "seconds the planet holds before it unrolls"},
            "unroll": {"type": "number", "default": 1.4, "min": 0.6, "max": 3.0, "unit": "s",
                       "doc": "seconds the unroll takes"}},
        "macro": {"slots": ["a"], "ops": [
            {"op": "set_camera_hint", "slot": "a", "planet": True, "hold_s": "min(hold, dur*0.3)",
             "unroll_s": "max(0.2, min(unroll, dur*0.6))"}]},
    },
    "beat-drop-whip-montage": {
        "title": "Beat-drop whip montage",
        "description": "Four views of one ride whipped together on consecutive beats from the drop, alternating "
                       "direction, with a flash on the drop clip. Bind four clips of the same source.",
        "tags": ["drop", "whip", "montage", "beat", "fast"], "moods": ["energetic"],
        "params": {"beats": {"type": "number", "default": 0.25, "min": 0.125, "max": 0.5, "unit": "beats"},
                   "duck": {"type": "number", "default": -3, "min": -9, "max": 0, "unit": "db"}},
        "requires": ["whip@1", "flash@1"],
        "macro": {"slots": ["a", "b", "c", "d"], "ops": [
            {"op": "add_effect", "slot": "b", "use": {"ref": "flash@1"}},
            {"op": "set_transition", "into_slot": "b", "use": {"ref": "whip@1", "params": {"direction": "right"}},
             "beats": "beats"},
            {"op": "set_transition", "into_slot": "c", "use": {"ref": "whip@1", "params": {"direction": "left"}},
             "beats": "beats"},
            {"op": "set_transition", "into_slot": "d", "use": {"ref": "whip@1", "params": {"direction": "right"}},
             "beats": "beats"},
            {"op": "duck", "from": "start_b", "to": "end_d", "gain_db": "duck"}]},
    },
}
