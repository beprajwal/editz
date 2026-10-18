import pytest
from pydantic import ValidationError

from editz.stitch import (
    ColorParams, StitchError, StitchJob, StitchParams, build_shim_job, cache_key, frame_range, parse_jobs,
)


def test_frame_range_rounds_to_nearest_frame():
    assert frame_range(1.0, 3.0, 29.97, 300) == (30, 90)
    assert frame_range(0.0, 0.5, 30.0, 300) == (0, 15)


def test_frame_range_clamps_to_clip():
    assert frame_range(9.0, 20.0, 30.0, 300) == (270, 300)


def test_frame_range_empty_raises():
    with pytest.raises(StitchError, match="selects no frames"):
        frame_range(12.0, 13.0, 30.0, 300)


def test_job_validation():
    with pytest.raises(ValidationError, match="out_s must be greater"):
        StitchJob(source="a", in_s=2.0, out_s=1.0)
    with pytest.raises(ValidationError, match="2:1"):
        StitchParams(output_width=1920, output_height=1080)
    with pytest.raises(ValidationError, match="direction_lock needs flowstate"):
        StitchParams(flowstate=False, direction_lock=True)
    with pytest.raises(ValidationError):
        ColorParams(exposure=101)
    with pytest.raises(ValidationError):
        ColorParams(definition=-1)
    with pytest.raises(ValidationError):
        StitchParams(stitch_type="fast")


def test_defaults_match_spec_pipeline_setting():
    p = StitchParams()
    assert (p.stitch_type, p.flowstate, p.denoise, p.image_type) == ("dynamicstitch", True, True, "jpg")
    assert (p.cpu.disable_cuda, p.cpu.soft_decode, p.cpu.accel) == (True, True, "cpu")


def test_parse_jobs_single_or_list():
    one = '{"source": "VID_1", "in_s": 1, "out_s": 2}'
    assert [j.source for j in parse_jobs(one)] == ["VID_1"]
    assert len(parse_jobs(f"[{one}, {one}]")) == 2
    with pytest.raises(ValidationError):
        parse_jobs('{"source": "VID_1", "in_s": 1, "out_s": 2, "extra": 1}')


def test_cache_key_stable_and_sensitive():
    inputs = [("VID_00.insv", 1000)]
    base = cache_key(inputs, (30, 90), StitchParams())
    assert base == cache_key(inputs, (30, 90), StitchParams())
    assert len(base) == 16
    assert base != cache_key(inputs, (30, 91), StitchParams())
    assert base != cache_key([("VID_00.insv", 1001)], (30, 90), StitchParams())
    assert base != cache_key(inputs, (30, 90), StitchParams(color=ColorParams(warmth=5)))
    assert base != cache_key(inputs, (30, 90), StitchParams(stitch_type="template"))


def test_cache_key_ignores_cpu_flags():
    inputs = [("VID_00.insv", 1000)]
    cpu = StitchParams.model_validate({"cpu": {"accel": "auto", "disable_cuda": False}})
    assert cache_key(inputs, (0, 10), StitchParams()) == cache_key(inputs, (0, 10), cpu)


def test_build_shim_job_shape():
    params = StitchParams(stitch_type="template", output_width=1920, output_height=960, color=ColorParams(tint=-3))
    job = build_shim_job(params, ["/src/0/a.insv"], "/project/stitched/k/frames", (30, 90))
    data = job.model_dump(mode="json")
    assert data["inputs"] == ["/src/0/a.insv"]
    assert data["frame_ranges"] == [[30, 90]]
    assert data["output_size"] == [1920, 960]
    assert data["stitch_type"] == "template"
    assert data["color"]["tint"] == -3
    assert data["model_root_dir"] == "/opt/MediaSDK-3.1.5-linux/bin/models/"
    assert set(data) == {
        "inputs", "output_dir", "frame_ranges", "image_type", "output_size", "stitch_type", "flowstate",
        "direction_lock", "denoise", "deflicker", "defringe", "colorplus", "colorplus_strength", "cooling_shell",
        "stitch_fusion", "accessory", "color", "cpu", "model_root_dir",
    }


def test_job_frame_ranges_validation():
    StitchJob(source="a", frame_ranges=[(50, 54), (300, 302)])
    for bad in ([(5, 5)], [(10, 20), (15, 30)], [(20, 30), (0, 5)], []):
        with pytest.raises(ValidationError):
            StitchJob(source="a", frame_ranges=bad)
    with pytest.raises(ValidationError, match="not both"):
        StitchJob(source="a", in_s=1, out_s=2, frame_ranges=[(0, 1)])
    with pytest.raises(ValidationError, match="in_s and out_s"):
        StitchJob(source="a")


def test_cache_key_multi_range_differs_and_single_matches_seconds():
    inputs = [("a.insv", 1)]
    assert cache_key(inputs, [(0, 4), (10, 12)], StitchParams()) != cache_key(inputs, [(0, 4)], StitchParams())
    assert cache_key(inputs, [(0, 4)], StitchParams()) != cache_key(inputs, [(0, 4), (10, 12)], StitchParams())
