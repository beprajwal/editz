"""Shared role fixtures."""
from editz.assetlib.models import Provenance
from editz.assetlib.roles import RoleSpec

PROMPT = """Look at the plan and add one tasteful library effect on the strongest clip.
Prefer subtle effects; never stack more than one per clip.
"""


def spec(**kw) -> RoleSpec:
    data = {"slug": "accent-artist", "title": "Accent Artist", "what": "adds one subtle effect where it helps",
            "hook": "after-cameraman", "inputs": ["plan", "library-digest"],
            "tools": ["library_search", "library_show", "check_plan"], "output": "plan-patch"}
    data.update(kw)
    return RoleSpec.model_validate(data)


def provenance() -> Provenance:
    return Provenance(origin="agent", agent="director", project="trip", run="run-test")
