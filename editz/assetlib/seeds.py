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

RECIPES: dict[str, dict] = {}
