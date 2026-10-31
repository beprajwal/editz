"""Light effects per clip (#38): a push-in through the field of view, a vignette that pulses on the beat, a short
flash on a drop, a soft glow and film grain. All opt-in (a clip's `effects`), deterministic (the grain is seeded
from the reel and clip) and cheap: one filter or a small split/blend per clip, no extra passes.

push_in is applied in reframe (the virtual camera's field of view narrows smoothly over the clip, so it is a
real optical push on the sphere, not a crop); the rest are filters on the clip in compose, before the look.
Times inside a clip's filters start at 0 at its first frame.
"""
import hashlib
from dataclasses import replace

from editz.camera import Pose
from editz.edit import Effects

VIGNETTE_BASE, VIGNETTE_PEAK = 0.35, 0.25  # radians: resting lens angle, and how much a beat adds
VIGNETTE_DECAY = 9.0  # 1/s: how fast a beat's pulse fades
FLASH_GAIN, FLASH_S = 0.16, 0.12  # brightness added on the first frame, fading out over FLASH_S
GLOW_SIGMA = 0.012  # gaussian sigma as a share of the frame width
GLOW_MIX = 0.6  # opacity of the screen-blended blurred copy at glow 1.0


def apply_push(poses: list[Pose], push: float) -> list[Pose]:
    """Narrow the fov by `push` (share) over the clip, smoothstep-eased (still at both ends)."""
    if not push or len(poses) < 2:
        return poses
    n = len(poses) - 1
    out = []
    for k, p in enumerate(poses):
        u = k / n
        e = u * u * (3 - 2 * u)
        out.append(replace(p, fov=round(max(20.0, p.fov * (1 - push * e)), 4)))
    return out


def seed_for(salt: str) -> int:
    return int(hashlib.sha256(salt.encode()).hexdigest()[:8], 16) % 2147483647


def beat_phase(clip_start_s: float, beats_reel: list[float], period: float) -> float:
    """Seconds from a clip's first frame to its first beat (0 when the grid is unknown)."""
    nxt = next((b for b in beats_reel if b >= clip_start_s - 1e-6), None)
    return 0.0 if nxt is None or period <= 0 else (nxt - clip_start_s) % period


def chain(fx: Effects | None, i: int, clip_start_s: float, beats_reel: list[float], bpm: float | None, width: int,
          seed_salt: str) -> list[str]:
    """Filter lines turning [r<i>] into [c<i>] (empty: no effects, the clip stays [c<i>])."""
    if fx is None or not (fx.vignette_pulse or fx.flash or fx.glow or fx.grain):
        return []
    simple = []
    if fx.flash:
        simple.append(f"eq=brightness='{FLASH_GAIN}*max(0,1-t/{FLASH_S})':eval=frame")
    if fx.vignette_pulse:
        period = 60.0 / bpm if bpm else 0.5
        ph = beat_phase(clip_start_s, beats_reel, period)
        simple.append(f"vignette=angle='{VIGNETTE_BASE}+{VIGNETTE_PEAK}*exp(-{VIGNETTE_DECAY}*"
                      f"mod(t-{ph:.4f}+{100 * period:.4f},{period:.4f}))':eval=frame")
    if fx.grain:
        simple.append(f"noise=c0s={fx.grain}:c0f=t+u:all_seed={seed_for(seed_salt)}")
    lines = []
    src = f"[r{i}]"
    if fx.glow:
        sigma = max(1.0, GLOW_SIGMA * width)
        lines.append(f"{src}format=gbrp,split[ga{i}][gb{i}];[gb{i}]gblur=sigma={sigma:.1f}[gc{i}];"
                     f"[ga{i}][gc{i}]blend=all_mode=screen:all_opacity={fx.glow * GLOW_MIX:.3f},format=yuv420p"
                     + (f",{','.join(simple)}" if simple else "") + f"[c{i}]")
    else:
        lines.append(f"{src}{','.join(simple)}[c{i}]")
    return lines
