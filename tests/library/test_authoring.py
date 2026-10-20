"""Authoring test seams replace only expensive render/QA, never static compilation or storage."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.assetlib.store import Library, LibraryError


def graph(brightness=0.05):
    return {"engine": "graph", "inputs": 1, "frames": "same",
            "nodes": [{"id": "tone", "filter": "eq", "params": {"brightness": brightness}, "in": ["in0"]}],
            "out": "tone"}


def fake_preview(manifest, payload, workdir, **kwargs):
    from editz.fx.render import Preview
    workdir.mkdir(parents=True, exist_ok=True)
    for name in ("clip.mp4", "still.png", "sheet.png"):
        (workdir / name).write_bytes(name.encode())
    return Preview(workdir / "clip.mp4", workdir / "still.png", workdir / "sheet.png", {"elapsed_s": .01})


def measured(manifest, payload, workdir, **kwargs):
    preview = fake_preview(manifest, payload, workdir)
    return {"content_sha256": manifest.content_sha256, "passed": False,
            "gates": {**{f"G{i}": {"passed": True} for i in range(10)},
                      "G10": {"passed": False, "status": "pending"}}, "flags": [],
            "preview": {k: str(getattr(preview, k)) for k in ("video", "still", "sheet")}}


def session(tmp_path, **kwargs):
    from editz.assetlib.authoring import AuthoringSession
    return AuthoringSession(tmp_path / "sessions", Library(tmp_path / "library"), scope_id="project/reel-plan-v1",
                            allowed_kinds={"effect", "filter", "transition", "look", "graphic"}, invention="normal",
                            previewer=fake_preview, validator=measured, **kwargs)


def draft(s, name="gentle-tone", **changes):
    args = dict(kind="effect", engine="graph", name=name, payload=graph(), description="A gentle lift")
    args.update(changes)
    return s.draft(**args)


def test_static_draft_replays_across_process_instances_and_is_not_published(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    assert made["errors"] == []
    assert draft(session(tmp_path)) == made
    info = s.draft_info(made["draft_id"])
    assert info["manifest"].content_sha256 == made["content_sha256"]
    assert json.loads(info["payload"]["graph.json"]) == graph()
    assert s.library.list() == []
    assert s.session_dir.parent == (tmp_path / "sessions").resolve()


def test_static_failure_is_returned_with_draft_and_cannot_save(tmp_path):
    s = session(tmp_path)
    result = draft(s, payload=graph(55))
    assert result["draft_id"] and result["errors"]
    assert s.save(result["draft_id"])["status"] == "invalid"
    assert not s.library.list()


def test_strict_pathless_models_and_kind_permissions(tmp_path):
    from editz.assetlib.authoring import DraftArgs, PreviewArgs, SearchArgs, SaveArgs
    with pytest.raises(ValidationError):
        DraftArgs(kind="effect", engine="graph", name="hello", payload=graph(), path="/tmp/a")
    with pytest.raises(ValidationError):
        PreviewArgs(draft_id="../other")
    with pytest.raises(ValidationError):
        PreviewArgs(draft_id="d-" + "a" * 32, ref="hello@1")
    with pytest.raises(ValidationError):
        SaveArgs(draft_id="d-" + "a" * 32, qa={"passed": True})
    with pytest.raises(ValidationError):
        SearchArgs(limit=31)
    with pytest.raises((ValidationError, LibraryError)):
        draft(session(tmp_path), kind="role")
    s = session(tmp_path)
    s.allowed_kinds = frozenset({"look"})
    with pytest.raises(LibraryError, match="allowed"):
        draft(s)


def test_six_distinct_drafts_limit_survives_resume_and_replay(tmp_path):
    s = session(tmp_path)
    first = draft(s)
    for i in range(1, 6):
        draft(s, payload=graph((i + 10) / 100))
    assert draft(session(tmp_path)) == first
    with pytest.raises(LibraryError, match="draft"):
        draft(session(tmp_path), payload=graph(.3))


def test_schema_provides_actual_whitelist_and_expression_bounds(tmp_path):
    s = session(tmp_path)
    schema = s.schema("effect", "graph")
    assert schema["schema"]["properties"]["nodes"]["maxItems"] == 24
    assert schema["filters"]["eq"]["options"]["brightness"]["minimum"] == -.5
    assert "sin" in s.schema("transition", "xfade-expr")["functions"]
    with pytest.raises((LibraryError, ValidationError)):
        s.schema("effect", "python")


@pytest.mark.parametrize("kind,engine", [
    ("transition", "graph"), ("transition", "xfade-expr"), ("effect", "graph"),
    ("filter", "graph"), ("look", "graph"), ("look", "look"),
])
def test_schema_worked_examples_are_copyable_valid_drafts(tmp_path, kind, engine):
    s = session(tmp_path)
    examples = s.schema(kind, engine)["examples"]
    assert len(examples) == 3
    for example in examples:
        args = example["draft"]
        assert example["description"] and args["kind"] == kind and args["engine"] == engine
        assert not (kind == "look" and args.get("params"))
        result = s.draft(**args)
        assert result["errors"] == [], (example, result["errors"])
        assert s.draft_info(result["draft_id"])["manifest"].provenance.request


def test_pending_save_and_controller_qa_only_publication(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    report = s.validate(made["draft_id"])
    assert report["gates"]["G9"]["passed"] and not report["gates"]["G10"]["passed"]
    saved = s.save(made["draft_id"], request_id="lift")
    assert saved["status"] == "pending_qa" and saved["ref"] is None
    assert not s.library.list()
    assert session(tmp_path).save(made["draft_id"], request_id="lift") == saved
    result = session(tmp_path).finalize(made["draft_id"], {"passed": True, "reason": "Read clearly"})
    assert result["status"] == "published"
    assert s.library.get(result["ref"]).validation["gates"]["G10"]["passed"]
    assert session(tmp_path).finalize(made["draft_id"], {"passed": True, "reason": "Read clearly"}) == result


def test_authoring_publishes_shared_asset_discovered_and_reused_by_second_project(tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    from test_store import sample
    shared = tmp_path / "shared"
    one = Library(shared, overlay=tmp_path / "one" / "library")
    two = Library(shared, overlay=tmp_path / "two" / "library")
    local = one.publish(*sample(name="local-tone"))
    first = AuthoringSession(tmp_path / "one" / "authoring", one, scope_id="one",
                             allowed_kinds={"effect"}, invention="normal", validator=measured)
    made = draft(first)
    first.save(made["draft_id"])
    result = first.finalize(made["draft_id"], {"passed": True})
    assert one.get(result["ref"]).path.is_relative_to(shared)
    assert one.get(local.ref).path.is_relative_to(one.overlay)
    second = AuthoringSession(tmp_path / "two" / "authoring", two, scope_id="two",
                              allowed_kinds={"effect"}, invention="normal", validator=measured)
    assert [row["ref"] for row in second.search(kind="effect")] == [result["ref"]]
    assert second.save(draft(second)["draft_id"])["ref"] == result["ref"]
    assert len(Library(shared).list()) == 1


def test_rejected_qa_never_publishes_and_cannot_rewrite_outcome(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    s.save(made["draft_id"])
    rejected = s.finalize(made["draft_id"], {"passed": False, "reason": "Artifacts"})
    assert rejected["status"] == "rejected" and not s.library.list()
    with pytest.raises(LibraryError, match="final"):
        s.finalize(made["draft_id"], {"passed": True})


def test_budget_skip_needs_controller_authorization(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    s.save(made["draft_id"])
    with pytest.raises(LibraryError, match="budget"):
        s.finalize(made["draft_id"], {"passed": True, "skipped": "budget"}, budget_token=True)
    token = object()
    controller = session(tmp_path, budget_authorizer=lambda value: value is token)
    result = controller.finalize(made["draft_id"], {"passed": True, "skipped": "budget"}, budget_token=token)
    asset = s.library.get(result["ref"])
    assert "qa-skipped" in asset.flags


def test_failed_numeric_gate_and_wrong_hash_cannot_queue(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    def fail(manifest, payload, workdir, **kwargs):
        report = measured(manifest, payload, workdir)
        report["gates"]["G4"] = {"passed": False}
        return report
    s.validator = fail
    assert s.save(made["draft_id"])["status"] == "invalid"
    assert not s.library.list()
    s2 = session(tmp_path / "hash")
    s2.validator = lambda *a, **kw: {**measured(*a, **kw), "content_sha256": "0" * 64}
    with pytest.raises(LibraryError, match="hash"):
        s2.validate(draft(s2)["draft_id"])


def test_persistent_budget_reservations_and_exact_reuse(tmp_path):
    from editz.config import Config
    config = Config(library={"invent": "normal", "budget": {"max_new_assets": 1}})
    s = session(tmp_path, config=config)
    first = draft(s)
    s.save(first["draft_id"])
    second = draft(s, name="second-tone")
    with pytest.raises(LibraryError, match="budget"):
        session(tmp_path, config=config).save(second["draft_id"])
    result = s.finalize(first["draft_id"], {"passed": True})
    other = session(tmp_path / "other")
    other.library = s.library
    replay = draft(other)
    assert other.save(replay["draft_id"])["ref"] == result["ref"]
    assert other.save(replay["draft_id"])["status"] == "reused"


def test_preview_count_replay_and_reel_requires_explicit_context(tmp_path):
    from editz.config import Config
    config = Config(library={"authoring": {"max_previews_per_call": 1}})
    s = session(tmp_path, config=config)
    made = draft(s)
    preview = s.preview(draft_id=made["draft_id"])
    assert preview.sheet.read_bytes() == b"sheet.png"
    assert session(tmp_path, config=config).preview(draft_id=made["draft_id"]).sheet == preview.sheet
    another = draft(s, name="other-tone")
    with pytest.raises(LibraryError, match="preview"):
        s.preview(draft_id=another["draft_id"])
    with pytest.raises(LibraryError, match="reel"):
        session(tmp_path / "reel").preview(ref="none@1", on="reel")


def test_fork_and_frozen_digest(tmp_path):
    s = session(tmp_path)
    frozen = s.snapshot_digest("crafter", kinds=["effect"])
    made = draft(s)
    s.save(made["draft_id"])
    asset = s.finalize(made["draft_id"], {"passed": True})
    assert session(tmp_path).snapshot_digest("crafter", kinds=["effect"]) == frozen == []
    forked = s.fork(asset["ref"], name="forked-tone")
    info = s.draft_info(forked["draft_id"])
    assert info["manifest"].provenance.parent == asset["ref"]
    assert len(s.search(kind="effect")) == 1
    assert s.show(asset["ref"])["manifest"]["name"] == "gentle-tone"


def test_symlinks_payload_corruption_and_changed_scope_limits_refused(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    info = s.draft_info(made["draft_id"])
    file = s.session_dir / "drafts" / made["draft_id"] / "payload" / "graph.json"
    file.write_text('{}')
    with pytest.raises(LibraryError, match="hash|content"):
        s.draft_info(made["draft_id"])
    other = session(tmp_path / "symlink")
    (other.session_dir / "attempts.jsonl").unlink()
    (other.session_dir / "attempts.jsonl").symlink_to(tmp_path / "outside")
    with pytest.raises(LibraryError):
        draft(other)


def test_concurrent_save_reserves_once_and_draft_replay_is_atomic(tmp_path):
    s = session(tmp_path)
    def work(_):
        current = session(tmp_path)
        made = draft(current)
        return current.save(made["draft_id"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(work, range(8)))
    assert all(x == results[0] for x in results)
    assert len(list((s.session_dir / "drafts").iterdir())) == 1


def test_validation_replays_without_render_and_preview_artifacts_are_verified(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    first = s.validate(made["draft_id"])
    def no_render(*args, **kwargs):
        raise AssertionError("cached validation should not rerender")
    resumed = session(tmp_path)
    resumed.validator = no_render
    assert resumed.validate(made["draft_id"]) == first
    resumed.draft_info(made["draft_id"])["previews"]["sheet"].write_bytes(b"tampered")
    with pytest.raises(LibraryError, match="integrity"):
        resumed.validate(made["draft_id"])


def test_same_content_reuses_with_changed_metadata_and_show_has_preview(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    s.save(made["draft_id"])
    result = s.finalize(made["draft_id"], {"passed": True})
    second = draft(s, description="New descriptive metadata")
    assert s.save(second["draft_id"])["status"] == "reused"
    shown = s.show(result["ref"], with_preview=True)
    assert shown["sheet"].read_bytes() == b"sheet.png"


def test_scope_configuration_cannot_reset_invention_and_missing_state_fails_closed(tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    s = session(tmp_path)
    made = draft(s)
    s.save(made["draft_id"])
    with pytest.raises(LibraryError, match="limits"):
        AuthoringSession(s.root, s.library, scope_id=s.scope_id, invention="bold", allowed_kinds=s.allowed_kinds)
    (s.session_dir / "state.json").unlink()
    with pytest.raises(LibraryError, match="state"):
        session(tmp_path)


def test_interruption_after_publish_recovers_exact_version(tmp_path, monkeypatch):
    s = session(tmp_path)
    made = draft(s)
    s.save(made["draft_id"])
    original = s._persist
    def interrupted(state, action, *args, **kwargs):
        if action == "published":
            raise OSError("interrupted after immutable publication")
        return original(state, action, *args, **kwargs)
    monkeypatch.setattr(s, "_persist", interrupted)
    with pytest.raises(OSError):
        s.finalize(made["draft_id"], {"passed": True})
    assert len(s.library.list()) == 1
    recovered = session(tmp_path).finalize(made["draft_id"], {"passed": True})
    assert s.library.get(recovered["ref"]).manifest.version == 1


def test_numeric_report_cannot_claim_visual_qa_and_preview_cannot_escape(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    def forged(*args, **kwargs):
        report = measured(*args, **kwargs)
        report["passed"] = True
        report["gates"]["G10"] = {"passed": True, "skipped": "budget"}
        report["flags"] = ["qa-skipped"]
        return report
    s.validator = forged
    checked = s.validate(made["draft_id"])
    assert not checked["gates"]["G10"]["passed"] and "qa-skipped" not in checked["flags"]
    from editz.fx.render import Preview
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    s.previewer = lambda *a, **kw: Preview(outside, outside, outside, {})
    with pytest.raises(LibraryError, match="escaped"):
        s.preview(draft_id=made["draft_id"])


def test_failed_preview_does_not_reset_counter_on_reopen(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    def failed(*args, **kwargs):
        raise ValueError("render failed")
    s.previewer = failed
    with pytest.raises(ValueError, match="render failed"):
        s.preview(draft_id=made["draft_id"])
    with pytest.raises(LibraryError, match="consumed"):
        session(tmp_path).preview(draft_id=made["draft_id"])


def test_dependencies_are_pinned_before_hash_and_rejection_blocks_finalization(tmp_path):
    s = session(tmp_path)
    first = draft(s, kind="filter")
    s.save(first["draft_id"])
    ref = s.finalize(first["draft_id"], {"passed": True})["ref"]
    made = draft(s, name="dependent", requires=[ref.split("#")[0]])
    assert s.draft_info(made["draft_id"])["manifest"].requires == [ref]
    s.save(made["draft_id"])
    s.library.review(ref, "reject")
    with pytest.raises(LibraryError):
        s.finalize(made["draft_id"], {"passed": True})


def test_invalid_svg_is_static_error_not_unhandled_exception(tmp_path):
    s = session(tmp_path)
    result = draft(s, kind="graphic", engine="svg", payload={"template": {"version": 1}, "svg": "<script/>"})
    assert result["errors"] and result["draft_id"]


def test_look_freezes_derived_cube_before_validation_and_preserves_gate_hash(tmp_path):
    from editz.assetlib.migrate import resolved_look
    s = session(tmp_path)
    made = draft(s, kind="look", engine="look", name="warm-look", payload={"name": "warm-look"})
    assert not made["errors"]
    before = s.draft_info(made["draft_id"])
    assert set(before["payload"]) == {"look.json"}
    report = s.validate(made["draft_id"])
    info = s.draft_info(made["draft_id"])
    assert "look.cube" in info["payload"]
    assert report["content_sha256"] == info["manifest"].content_sha256 != made["content_sha256"]
    s.save(made["draft_id"])
    saved = s.finalize(made["draft_id"], {"passed": True})
    assert resolved_look(s.library.get(saved["ref"])).cube.read_bytes() == info["payload"]["look.cube"]


def test_disallowed_svg_external_reference_returns_static_error(tmp_path):
    s = session(tmp_path)
    result = draft(s, kind="graphic", engine="svg", name="bad-svg", payload={
        "template": {"version": 1, "name": "bad-svg", "description": "Bad", "width": 320, "height": 100,
                     "anchor": "bottom", "params": {}},
        "svg": '<svg xmlns="http://www.w3.org/2000/svg"><image href="file:///etc/passwd"/></svg>'})
    assert result["errors"]


def test_look_near_duplicate_hint_uses_baked_lut_distance(tmp_path):
    s = session(tmp_path)
    one = draft(s, kind="look", engine="look", name="look-one", payload={"name": "look-one"})
    s.save(one["draft_id"])
    ref = s.finalize(one["draft_id"], {"passed": True})["ref"]
    two = draft(s, kind="look", engine="look", name="look-two", payload={"name": "look-two"})
    checked = s.validate(two["draft_id"])
    assert checked["reuse_hint"] == {"ref": ref, "distance": 0.0}


def test_budget_full_save_does_not_run_expensive_validation(tmp_path):
    from editz.config import Config
    s = session(tmp_path, config=Config(library={"budget": {"max_new_assets": 1}}))
    s.save(draft(s)["draft_id"])
    second = draft(s, name="over-budget")
    def forbidden(*args, **kwargs):
        raise AssertionError("budget must be checked before rendering")
    s.validator = forbidden
    with pytest.raises(LibraryError, match="budget"):
        s.save(second["draft_id"])


def test_strict_qa_rejects_truthy_strings_and_pending_status(tmp_path):
    s = session(tmp_path)
    made = draft(s)
    s.save(made["draft_id"])
    for result in ({"passed": "true"}, {"passed": True, "status": "failed"},
                   {"passed": True, "status": "pending"}, {"passed": True, "budget_exhausted": True}):
        with pytest.raises(ValidationError):
            s.finalize(made["draft_id"], result)
    assert not s.library.list()


def test_actual_graph_validation_produces_png_and_waits_for_visual_qa(tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    from editz.fx.render import ValidationConfig
    from editz.fx.validation import validate_asset
    tiny = ValidationConfig(width=64, height=96, fps=6, duration=1, transition_frames=6,
                            cost={"effect_ms": 1e6, "filter_ms": 1e6, "transition_ms": 1e6})
    def actual(manifest, payload, workdir, **kwargs):
        return validate_asset(manifest, payload, workdir, config=tiny)
    s = AuthoringSession(tmp_path / "sessions", Library(tmp_path / "library"), scope_id="real-validation",
                         allowed_kinds={"effect"}, invention="low", validator=actual)
    made = draft(s)
    result = s.save(made["draft_id"])
    assert result["status"] == "pending_qa", result
    report = s.validate(made["draft_id"])
    assert all(report["gates"][f"G{i}"]["passed"] for i in range(10))
    assert not report["gates"]["G10"]["passed"]
    assert s.draft_info(made["draft_id"])["previews"]["sheet"].read_bytes().startswith(b"\x89PNG")
    assert not s.library.list()


def test_graph_look_freezes_cube_before_gates_and_rejects_tunables(tmp_path):
    from editz.assetlib.migrate import resolved_look
    s = session(tmp_path)
    made = draft(s, kind="look", engine="graph", name="graph-look", payload=graph(.02))
    assert not made["errors"]
    info = s.draft_info(made["draft_id"])
    assert set(info["payload"]) == {"graph.json"}
    report = s.validate(made["draft_id"])
    info = s.draft_info(made["draft_id"])
    assert set(info["payload"]) == {"graph.json", "look.cube"}
    assert report["content_sha256"] == info["manifest"].content_sha256
    s.save(made["draft_id"])
    result = s.finalize(made["draft_id"], {"passed": True})
    stored = s.library.get(result["ref"])
    from editz.fx.render import prepare_asset
    assert prepare_asset(stored.manifest, stored.payload(), s._cfg())[0].content_sha256 == report["content_sha256"]
    invalid = draft(s, kind="look", name="tunable-look", params={
        "amount": {"type": "number", "default": .1, "min": 0., "max": .2}})
    assert invalid["errors"]


def test_preview_parent_traversal_cannot_escape_callback_directory(tmp_path):
    from editz.fx.render import Preview
    s = session(tmp_path)
    made = draft(s)
    outside = s.session_dir / "outside.png"
    outside.write_bytes(b"private")
    def escaped(manifest, payload, workdir, **kwargs):
        path = workdir / ".." / "outside.png"
        return Preview(path, path, path, {})
    s.previewer = escaped
    with pytest.raises(LibraryError, match="escaped"):
        s.preview(draft_id=made["draft_id"])


def test_rejection_after_queue_cannot_finalize_as_published(tmp_path):
    s = session(tmp_path)
    one = draft(s)
    s.save(one["draft_id"])
    other = session(tmp_path / "other")
    other.library = s.library
    two = draft(other)
    other.save(two["draft_id"])
    first = s.finalize(one["draft_id"], {"passed": True})
    s.library.review(first["ref"], "reject")
    with pytest.raises(LibraryError):
        other.finalize(two["draft_id"], {"passed": True})
