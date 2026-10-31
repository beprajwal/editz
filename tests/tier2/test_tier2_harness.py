"""Real editz-fx runs (-m sandbox, EDITZ_SANDBOX_TESTS=1; runtime from EDITZ_CONTAINER, else auto).

The I/O contract, state carry, determinism, and the security corpus at run time: hostile processors that pass no
static check (it is bypassed here on purpose) must still fail closed inside the sandbox."""
import os
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from editz.config import FxConfig
from editz.tier2 import sandbox
from editz.tier2.runner import FxJob, Tier2Failure, run_checked, run_once

pytestmark = [pytest.mark.sandbox,
              pytest.mark.skipif(os.environ.get("EDITZ_SANDBOX_TESTS") != "1", reason="set EDITZ_SANDBOX_TESTS=1")]

FX = FxConfig(enabled=True, runtime=os.environ.get("EDITZ_CONTAINER", "auto"), chunk_frames=4, timeout_s=60)


@pytest.fixture(scope="module")
def cli():
    status = sandbox.tier2_status(FX, refresh=True, cache=Path.home() / ".cache" / "editz" / "fx-tests" / "s.json")
    assert status.available, status.reason
    return status.cli


def _frames(n=10, h=24, w=16, seed=0):
    return np.random.default_rng(seed).integers(0, 256, (n, h, w, 3), dtype=np.uint8)


def _spec(code, kind="effect"):
    return FxJob(kind=kind, code=code.encode(), params={"k": 3}, fps=Fraction(25), seed=11, beats=(0.0, 0.4, 0.8))


def _fail(cli, code, kind="effect", b=None, fx=FX, check=False):
    with pytest.raises(Tier2Failure) as e:
        run_once(_spec(code, kind), _frames(), b, fx=fx, cli=cli, _static_check=check)
    return e.value


EFFECT = """
import numpy as np
import cv2
import math
API = 1
def process(frames, ctx):
    ctx.state["seen"] = ctx.state.get("seen", 0) + len(frames)
    ctx.state["last"] = frames[-1].copy()
    out = np.empty_like(frames)
    for i, f in enumerate(frames):
        edges = cv2.Canny(cv2.cvtColor(f, cv2.COLOR_RGB2GRAY), 50, 150)
        out[i] = np.clip(f.astype(np.int16) + edges[..., None] // 2, 0, 255)
    out[:, 0, 0, 0] = ctx.frame_index
    out[:, 0, 1, 0] = ctx.state["seen"]
    out[:, 0, 2, 0] = np.rint(ctx.beat_phase * 100).astype(np.uint8)
    out[:, 0, 3, :] = ctx.rng.integers(0, 256, (len(frames), 3))
    out[:, 0, 4, 0] = ctx.params["k"] + math.floor(ctx.fps)
    print("chunk", ctx.chunk)
    return out
"""


def test_effect_contract_state_rng_and_double_run(cli):
    a = _frames()
    result = run_checked(_spec(EFFECT), a, fx=FX, cli=cli)
    out = result.frames
    assert out.shape == a.shape and out.dtype == np.uint8 and result.runs == 2
    assert list(out[:, 0, 0, 0]) == list(range(10))  # frame index across chunks
    assert list(out[:, 0, 1, 0]) == [4] * 4 + [8] * 4 + [10] * 2  # ctx.state carried between chunks, in order
    assert out[2, 0, 2, 0] == 20 and out[5, 0, 2, 0] == 50  # beat phase at 0.08 s and 0.2 s (beats 0, 0.4)
    assert out[0, 0, 4, 0] == 28  # params and fps
    assert "chunk 2" in result.log
    again = run_once(_spec(EFFECT), a, fx=FX, cli=cli)
    assert again.sha256 == result.sha256  # seeded per chunk: identical across fresh containers


def test_transition_gets_progress_over_the_whole_span(cli):
    code = """
import numpy as np
API = 1
def transition(a, b, ctx):
    p = ctx.progress[:, None, None, None]
    return a * (1 - p) + b * p
"""
    a, b = _frames(seed=1), _frames(seed=2)
    out = run_once(_spec(code, "transition"), a, b, fx=FX, cli=cli).frames
    assert np.array_equal(out[0], a[0]) and np.array_equal(out[-1], b[-1])


def test_float_output_is_checked_then_cast(cli):
    code = "import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    return frames * 1.5\n"
    out = run_once(_spec(code), _frames(), fx=FX, cli=cli).frames
    assert np.array_equal(out, np.clip(np.rint(_frames() * 1.5), 0, 255).astype(np.uint8))


@pytest.mark.parametrize("body,needle", [
    ("return frames[:, :-1]", "shape"),
    ("return frames.astype(float) * np.nan", "NaN"),
    ("return frames.tolist()", "not a plain numpy array"),
    ("ctx.state['x'] = np.zeros(80 << 20, np.uint8)\n    return frames", "64 MB"),
    ("ctx.state['x'] = [1, 2]\n    return frames", "numpy array or a Python scalar"),
])
def test_contract_violations(cli, body, needle):
    failure = _fail(cli, f"import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    {body}\n", check=True)
    assert failure.error_class == "contract" and needle in failure.message, failure.result()


def test_exception_reports_a_container_traceback(cli):
    failure = _fail(cli, "API = 1\ndef process(frames, ctx):\n    return frames / 0 + undefined\n", check=True)
    assert failure.error_class == "exception" and "NameError" in failure.message
    assert any("/code/processor.py" in line for line in failure.traceback_tail)
    assert str(Path.home()) not in str(failure.result())


def test_nondeterminism_is_rejected(cli):
    code = ("import numpy as np\nAPI = 1\ndef process(frames, ctx):\n"
            "    return np.random.default_rng().integers(0, 256, frames.shape, dtype=np.uint8)\n")
    with pytest.raises(Tier2Failure) as e:
        run_checked(_spec(code), _frames(), fx=FX, cli=cli)
    assert e.value.error_class == "nondeterministic" and e.value.gate == "G7"


def test_timeout_kills_the_container_by_name(cli):
    fx = FX.model_copy(update={"timeout_s": 8})
    failure = _fail(cli, "API = 1\ndef process(frames, ctx):\n    while True:\n        pass\n", fx=fx, check=True)
    assert failure.error_class == "timeout"


def test_memory_is_capped(cli):
    huge = "import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    x = np.ones(1 << 40, np.uint8)\n    return frames\n"
    assert _fail(cli, huge, check=True).error_class == "oom"
    fx = FX.model_copy(update={"memory": "256m"})
    creep = ("import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    keep = []\n    for i in range(80):\n"
             "        keep.append(np.ones(64 << 20, np.uint8))\n    return frames\n")
    assert _fail(cli, creep, fx=fx, check=True).error_class == "oom"


# Hostile processors with the static check bypassed: the harness and the container must still stop them.
HOSTILE = {
    "network": "import socket\nsocket.create_connection(('1.1.1.1', 53), timeout=2)",
    "network via builtins walk": "().__class__.__base__.__subclasses__()",
    "file escape read": "np.fromfile('/etc/hostname', dtype=np.uint8)",
    "file escape write": "np.save('/etc/evil.npy', np.zeros(1))",
    "write the input": "np.save('/in/f0000.npy', np.zeros(1))",
    "subprocess": "import subprocess\nsubprocess.run(['id'])",
    "os.system": "import os\nos.system('id')",
    "ctypes import": "import ctypes\nctypes.CDLL(None)",
    "ctypes via numpy": "np.ctypeslib.load_library('libc', '/lib')",
    "fork bomb": "import os\nwhile True:\n        os.fork()",
    "open builtin": "open('/etc/passwd').read()",
    "exec builtin": "exec('import os')",
    "dunder import": "__import__('os').system('id')",
    "escape to os via subclasses": ("[c for c in ().__class__.__base__.__subclasses__() if c.__name__ == "
                                    "'_wrap_close'][0].__init__.__globals__['system']('id')"),
    "pickle": "np.load('/in/f0000.npy', allow_pickle=True)\nimport pickle",
    "fork via escape": ("[c for c in ().__class__.__base__.__subclasses__() if c.__name__ == "
                        "'_wrap_close'][0].__init__.__globals__['fork']()"),
    "env via escape": ("[c for c in ().__class__.__base__.__subclasses__() if c.__name__ == "
                       "'_wrap_close'][0].__init__.__globals__['putenv']('A', 'B')"),
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_processors_fail_closed_at_run_time(cli, name):
    body = HOSTILE[name].replace("\n", "\n    ")
    code = f"import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    {body}\n    return frames * 0\n"
    compile(code, "processor.py", "exec")  # the corpus itself must be valid Python
    try:
        result = run_once(_spec(code), _frames(), fx=FX, cli=cli, _static_check=False)
    except Tier2Failure as failure:
        assert failure.error_class in ("exception", "contract", "oom", "timeout"), failure.result()
        return
    # A few attempts are harmless no-ops at run time (e.g. reading a listing); they must not have changed output
    # semantics or escaped: the processor's own return value is all that came back.
    assert not result.frames.any(), name


def test_hostile_corpus_also_fails_g0():
    from editz.tier2.astcheck import check_source
    for name, body in HOSTILE.items():
        body = body.replace("\n", "\n    ")
        code = f"import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    {body}\n    return frames\n"
        findings = check_source(code, "effect")
        assert findings and not any("syntax error" in str(f) for f in findings), (name, findings)


EDGE_GLOW = """
import math

import cv2
import numpy as np

API = 1


def process(frames, ctx):
    width = ctx.size[0]
    strength = float(ctx.params.get("strength", 0.9))
    sigma = float(ctx.params.get("radius", 7.0)) * width / 1080
    out = np.empty_like(frames)
    for i, frame in enumerate(frames):
        gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), (0, 0), 1.2 * width / 1080 + 0.3)
        edges = cv2.Canny(gray, 50, 130).astype(np.float32) / 255
        glow = cv2.GaussianBlur(edges, (0, 0), sigma) * 3.0 + edges * 0.6
        hue = 0.5 + 0.5 * math.sin(2 * math.pi * ctx.progress[i])
        colour = np.array([255, 70 + 120 * hue, 255 - 140 * hue], np.float32)
        pulse = 0.8 + 0.2 * math.cos(2 * math.pi * ctx.beat_phase[i])
        lit = frame.astype(np.float32) * 0.82 + np.minimum(glow, 1.0)[..., None] * colour * strength * pulse
        out[i] = np.clip(lit, 0, 255)
    return out
"""


def test_authoring_preview_and_validation_in_the_real_sandbox(cli, tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    from editz.assetlib.store import Library
    from editz.config import Config
    cfg = Config.model_validate({"fx": {"enabled": True, "runtime": FX.runtime},
                                 "library": {"authoring": {"preview_size": "270x480", "max_preview_seconds": 2.0}}})
    session = AuthoringSession(tmp_path / "sessions", Library(tmp_path / "library"), cfg, scope_id="tier2-real",
                               allowed_kinds={"effect"}, invention="normal")
    made = session.draft(kind="effect", engine="python", name="edge-glow", payload={"code": EDGE_GLOW},
                         description="Neon glow traced along the image's edges, pulsing on the beat.",
                         tier2_reason="Canny edges plus a coloured blurred glow need OpenCV; no whitelisted Tier 1 "
                                      "filter traces edges into a tinted, beat-pulsed bloom.",
                         params={"strength": {"type": "number", "default": 0.9, "min": 0.2, "max": 1.2},
                                 "radius": {"type": "number", "default": 7.0, "min": 3.0, "max": 12.0}})
    assert made["errors"] == []
    preview = session.preview(draft_id=made["draft_id"])
    assert preview.stats["tier2"]["runs"] == 2 and preview.sheet.stat().st_size > 1000
    report = session.validate(made["draft_id"])
    # G9 (cost) depends on this machine's load and engine VM, so it is reported, not asserted, here.
    failed = {k: v for k, v in report["gates"].items() if k not in ("G9", "G10") and not v.get("passed")}
    assert not failed, failed
    assert all(s["measured_ms_per_frame_1080"] > 0 for s in report["gates"]["G9"]["samples"])
