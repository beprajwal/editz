"""Stitch jobs: in/out seconds -> frame ranges -> ins-stitch-frames -> stitched/<key>/ cache."""
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from editz.sdkrun import MODELS_DIR

CACHE_VERSION = 1

StitchType = Literal["template", "optflow", "dynamicstitch", "aistitch"]
Accessory = Literal[
    "auto", "normal", "invisible_dive_case_air", "invisible_dive_case_water",
    "lens_guard_a", "lens_guard_s", "nd16", "nd32", "nd64",
]
Pm100 = Annotated[int, Field(ge=-100, le=100)]


class ColorParams(BaseModel):
    """MediaSDK base colour, baked in at stitch time (Colorist pass 1)."""

    model_config = ConfigDict(extra="forbid")

    exposure: Pm100 = 0
    highlights: Pm100 = 0
    shadows: Pm100 = 0
    contrast: Pm100 = 0
    brightness: Pm100 = 0
    blackpoint: Pm100 = 0
    saturation: Pm100 = 0
    vibrance: Pm100 = 0
    warmth: Pm100 = 0
    tint: Pm100 = 0
    definition: Annotated[int, Field(ge=0, le=100)] = 0


class CpuFlags(BaseModel):
    """No NVIDIA GPU here: these never change the image, so they are not part of the cache key."""

    model_config = ConfigDict(extra="forbid")

    disable_cuda: bool = True
    soft_encode: bool = True
    soft_decode: bool = True
    accel: Literal["auto", "cpu"] = "cpu"


class StitchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stitch_type: StitchType = "dynamicstitch"
    image_type: Literal["jpg", "png"] = "jpg"
    output_width: int = Field(3840, gt=0)
    output_height: int = Field(1920, gt=0)
    flowstate: bool = True
    direction_lock: bool = False
    denoise: bool = True
    deflicker: bool = False
    defringe: bool = False
    colorplus: bool = False
    colorplus_strength: float = Field(1.0, ge=0.0, le=1.0)
    cooling_shell: bool = False
    stitch_fusion: bool = False
    accessory: Accessory = "normal"
    color: ColorParams = ColorParams()
    cpu: CpuFlags = CpuFlags()

    @model_validator(mode="after")
    def _check(self) -> "StitchParams":
        if self.output_width != 2 * self.output_height:
            raise ValueError("output must be equirectangular 2:1 (output_width == 2 * output_height)")
        if self.direction_lock and not self.flowstate:
            raise ValueError("direction_lock needs flowstate")
        return self


class StitchJob(BaseModel):
    """One clip range to stitch. Plan 3 builds these from plan.json clips."""

    model_config = ConfigDict(extra="forbid")

    source: str
    in_s: float = Field(ge=0)
    out_s: float = Field(gt=0)
    params: StitchParams = StitchParams()

    @model_validator(mode="after")
    def _check(self) -> "StitchJob":
        if self.out_s <= self.in_s:
            raise ValueError("out_s must be greater than in_s")
        return self


JobsAdapter = TypeAdapter(StitchJob | list[StitchJob])


def parse_jobs(text: str) -> list[StitchJob]:
    jobs = JobsAdapter.validate_json(text)
    return jobs if isinstance(jobs, list) else [jobs]


class ShimJob(BaseModel):
    """The JSON ins-stitch-frames reads (container/shims/ins_stitch_frames.cc parse_job)."""

    model_config = ConfigDict(extra="forbid")

    inputs: list[str]
    output_dir: str
    frame_ranges: list[tuple[int, int]]
    image_type: Literal["jpg", "png"]
    output_size: tuple[int, int]
    stitch_type: StitchType
    flowstate: bool
    direction_lock: bool
    denoise: bool
    deflicker: bool
    defringe: bool
    colorplus: bool
    colorplus_strength: float
    cooling_shell: bool
    stitch_fusion: bool
    accessory: Accessory
    color: ColorParams
    cpu: CpuFlags
    model_root_dir: str = MODELS_DIR


class StitchError(Exception):
    pass


def frame_range(in_s: float, out_s: float, fps: float, frame_count: int) -> tuple[int, int]:
    """[start, end) frame indices for in/out seconds, clamped to the clip."""
    start = max(0, round(in_s * fps))
    end = min(frame_count, round(out_s * fps))
    if end <= start:
        raise StitchError(f"{in_s}-{out_s}s selects no frames (clip has {frame_count} at {fps} fps)")
    return start, end


def cache_key(inputs: list[tuple[str, int]], frames: tuple[int, int], params: StitchParams) -> str:
    """hash(source, in, out, stitch + base colour params). Source = file names + sizes, so the key
    survives moving the footage; in/out = the frame range they map to."""
    payload = {
        "v": CACHE_VERSION,
        "inputs": [list(i) for i in inputs],
        "frames": list(frames),
        "params": params.model_dump(mode="json", exclude={"cpu"}),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def build_shim_job(params: StitchParams, guest_inputs: list[str], guest_out: str, frames: tuple[int, int]) -> ShimJob:
    return ShimJob(
        inputs=guest_inputs,
        output_dir=guest_out,
        frame_ranges=[frames],
        image_type=params.image_type,
        output_size=(params.output_width, params.output_height),
        **params.model_dump(include={
            "stitch_type", "flowstate", "direction_lock", "denoise", "deflicker", "defringe", "colorplus",
            "colorplus_strength", "cooling_shell", "stitch_fusion", "accessory", "color", "cpu",
        }),
    )
