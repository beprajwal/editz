import json
from pathlib import Path

import pytest

from editz.edit import (
    DEFAULT_STYLES, SCHEMAS, CameraFile, ClipPlan, EditError, ReelPlan, load_camera, load_plan, save_model, schema,
)

KEY = "00000000000000aa"
SID = "VID_20261012_101500_007"


def plan_json(**over) -> dict:
    data = {
        "version": 1,
        "reel": 1,
        "clips": [{"id": "c1", "source": SID, "stitched": KEY, "in_s": 1.0, "out_s": 3.0,
                   "speed": [{"from_s": 2.0, "to_s": 3.0, "speed": 0.5}]}],
        "cues": [{"role": "hook", "text": "Wait for it", "start_s": 0.0, "end_s": 2.0},
                 {"role": "caption", "text": "Nepal, 2026", "start_s": 2.0, "end_s": 4.0,
                  "position": {"x": 0.5, "y": 0.3}}],
        "music": {"track": "click", "start_s": 0.5, "reason": "120 BPM"},
        "fonts": {"display": "Anton", "body": "Inter", "reason": "fast action"},
        "look": "warm-film",
    }
    data.update(over)
    return data


def camera_json(**over) -> dict:
    path = {"space": "stitched", "source": SID, "keyframes": [{"t": 1.0, "yaw": 0.0, "pitch": -5.0, "fov": 75.0},
                                                               {"t": 3.0, "yaw": 40.0, "pitch": 0.0, "fov": 70.0}]}
    path.update(over)
    return {"version": 1, "reel": 1, "clips": {"c1": path}}


def test_plan_roundtrip(tmp_path: Path):
    plan = ReelPlan.model_validate_json(json.dumps(plan_json()))
    assert plan.version == 1 and plan.fps == "source" and plan.clips[0].speed[0].blend == "auto"
    assert plan.cues[1].position.x == 0.5 and plan.cues[0].position is None
    assert plan.style_for(plan.cues[0]) == DEFAULT_STYLES["hook"]
    save_model(tmp_path / "plan.json", plan)
    assert load_plan(tmp_path / "plan.json") == plan


def test_camera_roundtrip(tmp_path: Path):
    cam = CameraFile.model_validate_json(json.dumps(camera_json()))
    assert cam.clips["c1"].keyframes[0].ease == "smooth" and cam.clips["c1"].smoothing_s == 0.25
    save_model(tmp_path / "camera.json", cam)
    assert load_camera(tmp_path / "camera.json") == cam


def test_proxy_space_camera_paths_are_refused():
    with pytest.raises(ValueError, match="scouting hints"):
        CameraFile.model_validate_json(json.dumps(camera_json(space="proxy")))


@pytest.mark.parametrize("bad", [
    {"keyframes": [{"t": 2.0, "yaw": 0.0, "pitch": 0.0}, {"t": 1.0, "yaw": 0.0, "pitch": 0.0}]},
    {"keyframes": []},
    {"keyframes": [{"t": 0.0, "yaw": "10", "pitch": 0.0}]},  # strict: no strings for numbers
    {"keyframes": [{"t": 0.0, "yaw": 190.0, "pitch": 0.0}]},
    {"keyframes": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 150.0}]},
    {"track": "../../etc/passwd"},
    {"zoom": 2},
])
def test_bad_camera_paths(bad):
    with pytest.raises(ValueError):
        CameraFile.model_validate_json(json.dumps(camera_json(**bad)))


@pytest.mark.parametrize(("over", "match"), [
    ({"clips": []}, "at least 1"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 3.0, "frames": [10, 30]}]}, "not both"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 3.0, "out_s": 1.0}]}, "out_s must be greater"),
    ({"clips": [{"id": "c1", "source": SID, "frames": [30, 30]}]}, "frames"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 3.0,
                 "speed": [{"from_s": 0.5, "to_s": 2.0, "speed": 2.0}]}]}, "inside the clip"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 4.0,
                 "speed": [{"from_s": 2.0, "to_s": 3.0, "speed": 2.0}, {"from_s": 2.5, "to_s": 3.5, "speed": 2.0}]}]},
     "overlap"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 2.0}] * 2}, "duplicate clip id"),
    ({"clips": [{"id": "C 1", "source": SID, "in_s": 1.0, "out_s": 2.0}]}, "pattern"),
    ({"cues": [{"role": "hook", "text": "x", "start_s": 2.0, "end_s": 2.0}]}, "end_s must be greater"),
    ({"cues": [{"role": "hook", "text": "   ", "start_s": 0.0, "end_s": 2.0}]}, "empty"),
    ({"cues": [{"role": "hook", "text": "x", "start_s": 0.0, "end_s": 1.0, "style": "neon"}]}, "unknown style"),
    ({"fonts": None}, "no fonts"),
    ({"platforms": ["reels"], "platform": "tiktok"}, "not both"),
    ({"music": {"track": "x", "start_s": "1"}}, "valid number"),
    ({"extra": 1}, "Extra inputs"),
])
def test_bad_plans(over, match):
    with pytest.raises(ValueError, match=match):
        ReelPlan.model_validate_json(json.dumps(plan_json(**over)))


def test_frames_clip_and_custom_style():
    plan = ReelPlan.model_validate_json(json.dumps(plan_json(
        clips=[{"id": "c1", "source": SID, "frames": [10, 30]}],
        styles={"neon": {"font": "display", "preset": "box", "size": 120, "animation": "typewriter"}},
        cues=[{"role": "cta", "text": "Follow", "start_s": 0.0, "end_s": 1.0, "style": "neon"}])))
    assert plan.clips[0].frames == (10, 30)
    assert plan.style_for(plan.cues[0]).preset == "box"


def test_schema_export():
    assert sorted(SCHEMAS) == ["camera", "plan"]
    s = schema("plan")
    assert s["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert s["properties"]["version"]["const"] == 1 and s["additionalProperties"] is False
    assert s["$defs"]["TextCue"]["additionalProperties"] is False
    c = schema("camera")
    assert c["$defs"]["CameraPath"]["properties"]["space"]["const"] == "stitched"
    with pytest.raises(EditError, match="unknown schema"):
        schema("nope")


def test_load_errors_are_one_line(tmp_path: Path):
    p = tmp_path / "plan.json"
    with pytest.raises(EditError, match="cannot read"):
        load_plan(p)
    p.write_text(json.dumps(plan_json(fps=29)))
    with pytest.raises(EditError, match=r"invalid plan .*plan.json: fps: "):
        load_plan(p)
    p.write_text("{not json")
    with pytest.raises(EditError, match="invalid plan"):
        load_plan(p)


def test_clip_frames_accessor():
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "in_s": 0.5, "out_s": 1.5}))
    assert (clip.in_s, clip.out_s, clip.frames) == (0.5, 1.5, None)


# ---- hardening: what an agent-written file may not do ----------------------------------------------------


def _bad_plan(**over):
    return ReelPlan.model_validate_json(json.dumps(plan_json(**over)))


@pytest.mark.parametrize(("raw", "match"), [
    ('{"version": 1, "clips": {"c1": {"space": "stitched", "source": "S", "keyframes": '
     '[{"t": NaN, "yaw": 0, "pitch": 0}]}}}', "finite|NaN|nan"),
    ('{"version": 1, "clips": {"c1": {"space": "stitched", "source": "S", "keyframes": '
     '[{"t": Infinity, "yaw": 0, "pitch": 0}]}}}', "finite|inf"),
])
def test_nan_and_infinity_are_refused(raw, match):
    with pytest.raises(ValueError, match=match):
        CameraFile.model_validate_json(raw)


def test_bounds_and_caps():
    with pytest.raises(ValueError, match="less than or equal to 86400"):
        _bad_plan(music={"track": "x.mp3", "start_s": 1e9})
    clip = {"id": "c1", "source": SID, "in_s": 0.0, "out_s": 1.0}
    with pytest.raises(ValueError, match="at most 200"):
        _bad_plan(clips=[{**clip, "id": f"c{i}"} for i in range(201)])
    with pytest.raises(ValueError, match="at most 50"):
        _bad_plan(music={"track": "x.mp3", "duck": [{"start_s": i, "end_s": i + 0.5} for i in range(51)]})
    with pytest.raises(ValueError, match="at most 20"):
        _bad_plan(styles={f"s{i}": {"font": "body"} for i in range(21)})
    with pytest.raises(ValueError, match="must not repeat"):
        _bad_plan(platforms=["reels", "reels"])
    with pytest.raises(ValueError, match="at most 8"):
        _bad_plan(platforms=[f"p{i}" for i in range(9)])
    with pytest.raises(ValueError, match="at most 16|more than 16"):
        CameraFile.model_validate_json(json.dumps(camera_json(stabilization={f"k{i}": 1 for i in range(17)})))
    with pytest.raises(ValueError, match="at most 64"):
        CameraFile.model_validate_json(json.dumps(camera_json(stabilization={"note": "x" * 65})))
    with pytest.raises(ValueError, match="at most 50"):
        CameraFile.model_validate_json(json.dumps(camera_json(subjects=list(range(51)))))


@pytest.mark.parametrize(("role", "n", "ok"), [("hook", 120, True), ("hook", 121, False), ("caption", 240, True),
                                              ("caption", 241, False), ("cta", 80, True), ("cta", 81, False)])
def test_text_length_caps_per_role(role, n, ok):
    cue = {"role": role, "text": "a" * n, "start_s": 0.0, "end_s": 1.0}
    if ok:
        assert _bad_plan(cues=[cue]).cues[0].text == "a" * n
    else:
        with pytest.raises(ValueError, match=f"a {role} cue is at most"):
            _bad_plan(cues=[cue])


@pytest.mark.parametrize(("text", "match"), [
    ("a\nb", "control character"), ("a\x00b", "control character"), ("a\x1bb", "control character"),
    ("a\u202eb", "bidirectional"), ("\u2066x", "bidirectional"),
    ("\u200b\u200d\ufeff", "only spaces or zero-width"), ("  \u200b ", "empty|zero-width"),
])
def test_cue_text_hygiene(text, match):
    with pytest.raises(ValueError, match=match):
        _bad_plan(cues=[{"role": "caption", "text": text, "start_s": 0.0, "end_s": 1.0}])
    assert _bad_plan(cues=[{"role": "caption", "text": "Caf\u00e9 \u2014 \u4e2d\u6587", "start_s": 0.0,
                            "end_s": 1.0}])


@pytest.mark.parametrize("track", ["/etc/passwd", "~/x.mp3", "../x.mp3", "a/../../x.mp3", "a\\b.mp3"])
def test_music_track_must_stay_in_the_music_folder(track):
    with pytest.raises(ValueError, match="inside the music folder"):
        _bad_plan(music={"track": track})
    assert _bad_plan(music={"track": "sub/dir/x.mp3"}).music.track == "sub/dir/x.mp3"


def test_version_is_required_with_a_hint(tmp_path: Path):
    for name, data, loader in (("plan.json", {k: v for k, v in plan_json().items() if k != "version"}, load_plan),
                               ("camera.json", {k: v for k, v in camera_json().items() if k != "version"},
                                load_camera)):
        (tmp_path / name).write_text(json.dumps(data))
        with pytest.raises(EditError, match=r'version: Field required \(add "version": 1\)'):
            loader(tmp_path / name)


def test_camera_track_must_be_under_the_clips_source():
    ok = camera_json(track=f"tracks/{SID}/s.json")
    assert CameraFile.model_validate_json(json.dumps(ok)).clips["c1"].track == f"tracks/{SID}/s.json"
    with pytest.raises(ValueError, match=f"under tracks/{SID}/"):
        CameraFile.model_validate_json(json.dumps(camera_json(track="tracks/OTHER/s.json")))


def test_speed_segments_on_frames_clips_are_checked():
    def clip(f, seg):
        return ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": f, "speed": [seg]}))
    assert clip([100, 200], {"from_s": 4.0, "to_s": 6.0, "speed": 0.5}).speed  # 25 fps fits
    with pytest.raises(ValueError, match="not inside the clip's frames"):
        clip([100, 200], {"from_s": 0.25, "to_s": 0.5, "speed": 0.5})  # would need > 240 fps
    with pytest.raises(ValueError, match="not inside the clip's frames"):
        clip([10, 20], {"from_s": 100.0, "to_s": 200.0, "speed": 0.5})  # would need < 1 fps


def test_duplicate_json_keys_are_refused(tmp_path: Path):
    good = json.dumps(plan_json())
    p = tmp_path / "plan.json"
    p.write_text(good.replace('"look": "warm-film"', '"look": "warm-film", "look": "other"'))
    with pytest.raises(EditError, match=r"invalid plan .*plan.json: duplicate key 'look'"):
        load_plan(p)
    p.write_text(good.replace('{"track": "click",', '{"track": "click", "track": "x",'))  # a nested repeat
    with pytest.raises(EditError, match="duplicate key 'track'"):
        load_plan(p)
    c = tmp_path / "camera.json"
    c.write_text(json.dumps(camera_json()).replace('"reel": 1', '"reel": 1, "reel": 2'))
    with pytest.raises(EditError, match="duplicate key 'reel'"):
        load_camera(c)
    p.write_text(good)
    assert load_plan(p).look == "warm-film"
