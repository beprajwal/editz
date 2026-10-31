"""Tier 2 authoring (spec §11.1, §4.2): engine python drafts, tier2_reason, sandbox previews and validation,
double counting against the invention budget, and the [fx] / --tier2 switches. The sandbox is a stand-in."""
import json

import pytest
from pydantic import ValidationError

from editz.assetlib.store import Library, LibraryError
from editz.config import Config
from editz.tier2 import sandbox

from test_tier2_runner import Fake

CODE = "import numpy as np\n\nAPI = 1\n\n\ndef process(frames, ctx):\n    return 255 - frames\n"
REASON = "Per-pixel inversion stands in for a pixel sort that no Tier 1 filter can express."


def config(enabled=True):
    cfg = Config.model_validate({"fx": {"enabled": enabled, "timeout_s": 60},
                                 "library": {"authoring": {"preview_size": "180x320", "max_preview_seconds": 1.0}}})
    return cfg


@pytest.fixture
def sandbox_stub(monkeypatch):
    fake = Fake(ms=0.2)  # 0.2 ms at 180x320 is 7.2 ms at 1080x1920: inside the 40 ms effect cap
    monkeypatch.setattr(sandbox, "tier2_status", lambda fx, **kw: sandbox.Tier2Status(True, "stub", "docker", "sha256:x"))
    monkeypatch.setattr(sandbox, "default_run", fake)
    return fake


def session(tmp_path, cfg=None, invention="normal", **kwargs):
    from editz.assetlib.authoring import AuthoringSession
    return AuthoringSession(tmp_path / "sessions", Library(tmp_path / "library"), cfg or config(),
                            scope_id="project/tier2", allowed_kinds={"effect", "filter", "transition"},
                            invention=invention, **kwargs)


def draft(s, **changes):
    args = dict(kind="effect", engine="python", name="pixel-invert", payload={"code": CODE},
                description="Inverts every pixel", tier2_reason=REASON)
    args.update(changes)
    return s.draft(**args)


def test_tier2_is_off_unless_enabled(tmp_path):
    s = session(tmp_path, config(enabled=False))
    with pytest.raises(LibraryError, match="Tier 2"):
        draft(s)
    assert "tier2" not in s.limits  # pre-v0.10 sessions resume unchanged


def test_tier2_reason_is_required_and_bounded(tmp_path):
    s = session(tmp_path)
    with pytest.raises(ValidationError, match="tier2_reason"):
        draft(s, tier2_reason=None)
    with pytest.raises(ValidationError):
        draft(s, tier2_reason="x" * 301)
    with pytest.raises(ValidationError, match="tier2_reason"):
        s.draft(kind="effect", engine="graph", name="g", description="d", tier2_reason="no",
                payload={"engine": "graph", "inputs": 1, "frames": "same", "out": "t",
                         "nodes": [{"id": "t", "filter": "eq", "params": {"contrast": 1.1}, "in": ["in0"]}]})


def test_python_draft_is_tier2_with_its_reason_in_the_payload(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    assert made["errors"] == []
    info = s.draft_info(made["draft_id"])
    assert info["manifest"].tier == 2 and info["manifest"].engine == "python"
    assert set(info["payload"]) == {"processor.py", "tier2.json"}
    assert json.loads(info["payload"]["tier2.json"]) == {"api": 1, "reason": REASON}
    assert s.limits["tier2"] is True


def test_static_check_errors_come_back_with_the_draft(tmp_path):
    s = session(tmp_path)
    made = draft(s, name="bad", payload={"code": "import os\nAPI = 1\ndef process(frames, ctx):\n    return frames\n"})
    assert made["errors"] and "import os is not allowed" in made["errors"][0]
    with pytest.raises(LibraryError, match="static errors"):
        s.preview(draft_id=made["draft_id"])


def test_schema_documents_the_processor_api(tmp_path):
    result = session(tmp_path).schema("transition", "python")
    assert "transition(a, b, ctx)" in result["tier2"]["api"] and "numpy" in result["tier2"]["imports"]
    assert result["examples"][0]["draft"]["engine"] == "python"
    with pytest.raises(LibraryError, match="Tier 2"):
        session(tmp_path / "off", config(False)).schema("effect", "python")


def test_preview_runs_twice_in_the_sandbox(tmp_path, sandbox_stub):
    s = session(tmp_path)
    made = draft(s)
    preview = s.preview(draft_id=made["draft_id"])
    assert preview.stats["tier2"]["runs"] == 2 and preview.sheet.is_file() and preview.still.is_file()
    assert len(sandbox_stub.calls) == 2
    assert all(c[c.index("--network") + 1] == "none" for c in sandbox_stub.calls)


def test_preview_rejects_a_nondeterministic_processor(tmp_path, monkeypatch, sandbox_stub):
    from editz.tier2.runner import Tier2Failure
    monkeypatch.setattr(sandbox, "default_run", Fake("random"))
    s = session(tmp_path)
    with pytest.raises(Tier2Failure) as e:
        s.preview(draft_id=draft(s)["draft_id"])
    assert e.value.error_class == "nondeterministic"


def test_unavailable_sandbox_is_a_structured_failure(tmp_path, monkeypatch):
    from editz.tier2.runner import Tier2Failure
    monkeypatch.setattr(sandbox, "tier2_status", lambda fx, **kw: sandbox.Tier2Status(False, "no editz-fx:1 image"))
    s = session(tmp_path)
    with pytest.raises(Tier2Failure) as e:
        s.preview(draft_id=draft(s)["draft_id"])
    assert e.value.error_class == "unavailable" and "editz-fx" in e.value.message


def test_slow_processor_fails_the_cost_gate(tmp_path, monkeypatch, sandbox_stub):
    monkeypatch.setattr(sandbox, "default_run", Fake(ms=5.0))  # 180 ms per 1080p frame
    s = session(tmp_path)
    report = s.validate(draft(s)["draft_id"])
    assert not report["gates"]["G9"]["passed"] and all(report["gates"][f"G{i}"]["passed"] for i in range(9))


def test_cost_is_also_measured_at_full_size(tmp_path, monkeypatch, sandbox_stub):
    """#115: a processor that is cheap at preview size but over the cap at 1080x1920 fails G9."""
    fake = Fake(ms=lambda size: 51.0 if size == [1080, 1920] else 0.2)  # 7.2 ms scaled from 180x320
    monkeypatch.setattr(sandbox, "default_run", fake)
    s = session(tmp_path)
    report = s.validate(draft(s)["draft_id"])
    g9 = report["gates"]["G9"]
    assert not g9["passed"] and all(report["gates"][f"G{i}"]["passed"] for i in range(9))
    sample = g9["samples"][0]
    assert sample["full_size_ms_per_frame_1080"] == 51.0 and sample["measured_ms_per_frame_1080"] == 51.0
    assert sample["preview_scaled_ms_per_frame_1080"] < 40 and "1080x1920" in sample["reason"]
    assert [1080, 1920] in [job["size"] for job in fake.jobs]


def test_validation_passes_measured_gates_and_records_the_reason(tmp_path, sandbox_stub):
    s = session(tmp_path)
    made = draft(s)
    report = s.validate(made["draft_id"])
    assert all(report["gates"][f"G{i}"]["passed"] for i in range(10)), {
        k: v for k, v in report["gates"].items() if not v.get("passed")}
    assert report["tier2"] == {"reason": REASON}
    assert report["gates"]["G9"]["samples"][0]["full_size_ms_per_frame_1080"] == 0.2
    assert report["gates"]["G10"]["status"] == "pending"


def test_validation_failures_are_structured(tmp_path, monkeypatch, sandbox_stub):
    monkeypatch.setattr(sandbox, "default_run", Fake("raise"))
    s = session(tmp_path)
    report = s.validate(draft(s)["draft_id"])
    failure = report["gates"]["G1"]["samples"][0]["failure"]
    assert failure["error_class"] == "exception" and failure["gate"] == "G1"
    assert str(tmp_path) not in json.dumps(report["gates"]["G1"])


def test_tier2_counts_double_against_the_invention_budget(tmp_path, sandbox_stub):
    s = session(tmp_path, invention="low")  # low = one new asset: a Tier 2 asset needs two
    with pytest.raises(LibraryError, match="counts double"):
        s.save(draft(s)["draft_id"])
    s = session(tmp_path / "normal", invention="normal")  # normal = three
    assert s.save(draft(s)["draft_id"])["status"] == "pending_qa"


def test_publish_then_fork_keeps_the_reason(tmp_path, sandbox_stub):
    s = session(tmp_path)
    s.library.tier2_available = True
    made = draft(s)
    assert s.save(made["draft_id"])["status"] == "pending_qa"
    published = s.finalize(made["draft_id"], {"passed": True, "reason": "looks right", "status": "passed"})
    assert published["status"] == "published"
    asset = s.library.get(published["ref"])
    assert asset.manifest.tier == 2
    fork = s.fork(published["ref"], name="pixel-invert-2")
    info = s.draft_info(fork["draft_id"])
    assert json.loads(info["payload"]["tier2.json"])["reason"] == REASON
    s.library.tier2_available = False
    with pytest.raises(LibraryError, match="build-image --fx"):
        s.library.get(published["ref"])
    assert s.library.search(kind="effect") == []  # unavailable Tier 2 assets are never offered


def test_run_options_carry_tier2_and_enable_fx_for_the_run(tmp_path):
    from editz.agents.context import RunOptions
    opts = RunOptions(tier2=True)
    assert opts.to_json()["tier2"] is True and RunOptions.from_json(opts.to_json()).tier2
    assert "tier2" not in RunOptions().to_json()  # older runs' scope ids are unchanged
