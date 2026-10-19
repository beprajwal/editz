"""Light effects (#38) and kinetic text presets: opt-in, deterministic, frame-exact."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import needs_ffmpeg
from test_compose import cfg_for, reel
from test_transitions import CLIPS3

from editz import ass
from editz.camera import Pose
from editz.compose import run_compose
from editz.config import SafeZone
from editz.edit import Effects
from editz.effects import apply_push, beat_phase, chain
from editz.mediainfo import count_frames
from editz.platforms import safe_rect


def fx(**kw) -> Effects:
    return Effects.model_validate_json(json.dumps(kw))


def test_push_in_narrows_the_view_smoothly():
    poses = [Pose(0.0, 0.0, 60.0)] * 11
    out = apply_push(poses, 0.1)
    assert out[0].fov == 60.0 and out[-1].fov == pytest.approx(54.0) and out[5].fov == pytest.approx(57.0)
    steps = [out[k].fov - out[k + 1].fov for k in range(10)]
    assert steps[0] < steps[5] and steps[-1] < steps[5]  # eased at both ends
    assert apply_push(poses, 0.0) is poses


def test_effect_chains():
    assert chain(None, 0, 0.0, [], 120.0, 1080, "s") == [] and chain(fx(push_in=0.1), 0, 0, [], 120.0, 1080, "s") == []
    flash, = chain(fx(flash=True), 2, 0.0, [], 120.0, 1080, "s")
    assert flash.startswith("[r2]eq=brightness='0.16*max(0,1-t/0.12)'") and flash.endswith("[c2]")
    pulse, = chain(fx(vignette_pulse=True), 0, 1.0, [0.5, 1.25, 1.75], 120.0, 1080, "s")
    assert "vignette=angle=" in pulse and "mod(t-0.2500+50.0000,0.5000)" in pulse
    glow, = chain(fx(glow=0.5, grain=6), 1, 0.0, [], None, 1000, "salt")
    assert "gblur=sigma=12.0" in glow and "all_opacity=0.300" in glow and "noise=c0s=6:c0f=t+u:all_seed=" in glow
    assert glow == chain(fx(glow=0.5, grain=6), 1, 0.0, [], None, 1000, "salt")[0]  # seeded: the same every time
    assert glow != chain(fx(glow=0.5, grain=6), 1, 0.0, [], None, 1000, "other")[0]
    assert beat_phase(1.0, [0.5, 1.25], 0.5) == pytest.approx(0.25) and beat_phase(9.0, [0.5], 0.5) == 0.0


@needs_ffmpeg
def test_effects_render_frame_exact_and_deterministic(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    clips = [{**CLIPS3[0], "effects": {"push_in": 0.15, "flash": True}},
             {**CLIPS3[1], "effects": {"vignette_pulse": True, "glow": 0.4, "grain": 8}}, CLIPS3[2]]
    project, _ = reel(tmp_path, clips, cfg)
    report = run_compose(project, 1, cfg)
    draft = Path(report["draft"])
    assert count_frames(draft) == report["frames"] == 180
    first = subprocess.run(["ffmpeg", "-v", "error", "-i", str(draft), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True, check=True).stdout
    again = run_compose(project, 1, cfg, force=True)
    second = subprocess.run(["ffmpeg", "-v", "error", "-i", again["draft"], "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                            capture_output=True, check=True).stdout
    assert first == second  # grain and pulses are seeded/deterministic
    frames = np.frombuffer(first, np.uint8).reshape(-1, 384, 216).astype(float)
    assert frames[0].mean() > frames[5].mean() + 3  # the flash on the first frames


RECT = safe_rect(SafeZone(top=0.1, bottom=0.1, left=0.05, right=0.05), 1080, 1920)


def _laid(lines):
    return ass.Laid(lines, 5, 540.0, 960.0, (300.0, 900.0, 780.0, 1020.0), True, False, 100)


def test_kinetic_text_presets():
    words = ass.Event("hook0", _laid(["ride the", "ridge"]), 1.0, 4.0, "words", (1.5, 2.0, 2.5, 3.0))
    tags, (text,) = ass._entry_tags(words)
    assert text.count(r"\alpha&HFF&") == 3 and r"\N" in text
    assert ass.word_times(words, 3) == [0, 500, 1000]
    nobeat = ass.Event("c", _laid(["a b c d"]), 0.0, 1.0, "words")
    assert ass.word_times(nobeat, 4) == [0, 250, 500, 500]  # never past the last half second
    tags, _ = ass._entry_tags(ass.Event("c", _laid(["hey"]), 0.0, 2.0, "bounce"))
    assert r"\fscx60" in tags and r"\fscx114" in tags and tags.endswith(r"\fscx100\fscy100)")
    tags, _ = ass._entry_tags(ass.Event("c", _laid(["hey"]), 0.0, 2.0, "mask"))
    assert r"\clip(300,1020,780,1020)\t(0,240,\clip(300,900,780,1020))" in tags and r"\move(" in tags
    doc = ass.document((1080, 1920), {"hook0": ("Font", 100, True, ass.style_for("outline", 100, "#FFFFFF",
                                                                                   "#000000"))}, [words])
    assert "Dialogue: 0,0:00:01.00,0:00:04.00,hook0" in doc
