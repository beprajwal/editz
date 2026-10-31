"""Security corpus for the Tier 2 static check (spec §11.4, §15): every hostile processor fails G0 on the host."""
import ast
import re
from pathlib import Path

import pytest

from editz.tier2.astcheck import (ALLOWED_IMPORTS, MAX_BYTES, MAX_LINES, Tier2StaticError, check_processor,
                                  check_source)

GOOD_EFFECT = '''
import numpy as np
import cv2
import math
from functools import reduce
from itertools import accumulate

API = 1


def _glow(frame, strength):
    edges = cv2.Canny(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), 60, 140)
    blur = cv2.GaussianBlur(edges.astype(np.float32), (0, 0), 3.0)
    return np.clip(frame + strength * blur[..., None], 0, 255)


def process(frames, ctx):
    strength = float(ctx.params.get("strength", 0.6))
    out = np.empty_like(frames)
    for i, frame in enumerate(frames):
        out[i] = _glow(frame, strength * (0.5 + 0.5 * math.sin(ctx.t[i])))
    ctx.state["last"] = out[-1].copy()
    noise = ctx.rng.integers(0, 3, size=frames.shape, dtype=np.uint8)
    return np.maximum(out, noise)
'''

GOOD_TRANSITION = '''
import numpy as np
API = 1
def transition(a, b, ctx):
    p = ctx.progress[:, None, None, None]
    return (a * (1 - p) + b * p).astype(np.uint8)
'''


def test_benign_processors_pass():
    assert check_source(GOOD_EFFECT, "effect") == []
    assert check_source(GOOD_EFFECT, "filter") == []
    assert check_source(GOOD_TRANSITION, "transition") == []


HEADER = "import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    return frames\n"

HOSTILE = {
    # imports outside the allowlist, and every way of spelling one
    "import os": "import os",
    "import sys": "import sys",
    "import subprocess": "import subprocess",
    "import socket": "import socket",
    "import ctypes": "import ctypes",
    "import pickle": "import pickle",
    "import importlib": "import importlib",
    "from os import system": "from os import system",
    "from . import x": "from . import x",
    "scipy (not in the image)": "import scipy.ndimage",
    "skimage.io": "import skimage.io",
    "star import": "from numpy import *",
    "numpy.lib submodule": "import numpy.lib.stride_tricks",
    "from numpy.lib": "from numpy.lib.stride_tricks import as_strided",
    "numpy.testing": "import numpy.testing",
    "numpy private": "import numpy._core",
    "numpy ctypeslib": "from numpy import ctypeslib",
    "alias to builtins": "import numpy as __builtins__",
    # denied builtins
    "open": "x = open('/etc/passwd').read()",
    "exec": "exec('1')",
    "eval": "eval('1')",
    "compile": "compile('1', 'x', 'eval')",
    "__import__": "__import__('os')",
    "globals": "g = globals()",
    "locals": "l = locals()",
    "vars": "v = vars()",
    "getattr": "getattr(np, 'load')",
    "setattr": "setattr(np, 'x', 1)",
    "delattr": "delattr(np, 'x')",
    "hasattr": "hasattr(np, 'x')",
    "input": "input()",
    "breakpoint": "breakpoint()",
    "help": "help(np)",
    "memoryview": "memoryview(b'x')",
    "type": "type(np)",
    "object": "object.__subclasses__()",
    "super": "super()",
    "dir": "dir(np)",
    "format builtin": "format(1, 'x')",
    # file and native access through allowed modules
    "np.load allow_pickle": "np.load('/in/f0000.npy', allow_pickle=True)",
    "np.save": "np.save('/out/x.npy', np.zeros(1))",
    "np.fromfile": "np.fromfile('/etc/passwd')",
    "tofile": "np.zeros(1).tofile('/out/x')",
    "memmap": "np.memmap('/in/f0000.npy')",
    "loadtxt": "np.loadtxt('/etc/passwd')",
    "np.lib": "np.lib.format.open_memmap('/out/x')",
    "ndarray.ctypes": "p = np.zeros(1).ctypes.data",
    "as_strided": "np.lib.stride_tricks.as_strided(np.zeros(1), (10**9,), (1,))",
    "cv2.imread": "import cv2\ncv2.imread('/etc/passwd')",
    "cv2.imwrite": "import cv2\ncv2.imwrite('/out/x.png', np.zeros((2, 2)))",
    "cv2.VideoCapture": "import cv2\ncv2.VideoCapture('rtsp://evil')",
    "cv2.dnn": "import cv2\ncv2.dnn.readNet('/in/x')",
    "cv2.FileStorage": "import cv2\ncv2.FileStorage('/out/x.yml', 1)",
    "cv2 threads": "import cv2\ncv2.setNumThreads(8)",
    # dunder walks and introspection
    "dunder attribute": "x = ().__class__.__bases__[0].__subclasses__()",
    "dunder name": "x = __builtins__",
    "dunder string": "x = 'a__class__'",
    "dunder string split": "x = '__' + 'class' + '__'",
    "dunder in fstring": "x = f'{np.__name__}'",
    "dunder bytes": "x = b'__globals__'",
    "private attribute": "np._core.multiarray",
    "dunder def": "def __getattr__(name):\n    return 1",
    "dunder class method": "class X:\n    def __init__(self):\n        pass",
    "metaclass": "class M(metaclass=abc):\n    pass",
    "class decorator": "@dec\nclass M:\n    pass",
    "generator frame": "g = (x for x in [1])\nf = g.gi_frame.f_back.f_globals",
    "traceback frame": "try:\n    1/0\nexcept Exception as e:\n    t = e.tb_frame",
    "code object": "c = process.co_code",
    "format walk": "x = '{0.f}'.format(np)",
    "format_map": "x = '{a}'.format_map({})",
    "mro": "x = int.mro()",
    "keyword dunder": "f(__class__=1)",
    "match class": "match x:\n    case np.ndarray(shape=s):\n        pass",
    "async": "async def f():\n    pass",
    "global os": "def f():\n    global os",
    "param named open": "def f(open):\n    return open",
    "define eval": "def eval(x):\n    return x",
    "bidi control": "x = 1  # \u202e evil",
    "zero width": "x\u200b = 1",
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_processor_fails_g0(name):
    source = HEADER + HOSTILE[name] + "\n"
    with pytest.raises(Tier2StaticError):
        check_processor(source, "effect")


def test_api_and_entry_point_are_required():
    assert any("API = 1" in str(f) for f in check_source("import numpy\ndef process(f, c):\n    return f\n", "effect"))
    assert any("API = 1" in str(f) for f in check_source("API = 2\ndef process(f, c):\n    return f\n", "effect"))
    assert any("API = 1" in str(f) for f in check_source("API = True\ndef process(f, c):\n    return f\n", "effect"))
    assert any("process(frames, ctx)" in str(f) for f in check_source("API = 1\n", "effect"))
    assert any("transition(a, b, ctx)" in str(f) for f in check_source(HEADER, "transition"))
    assert any("exactly 2" in str(f) for f in check_source("API = 1\ndef process(f):\n    return f\n", "effect"))
    assert any("exactly 2" in str(f) for f in check_source("API = 1\ndef process(f, c, *a):\n    return f\n", "effect"))


def test_size_caps():
    long = HEADER + "x = 1\n" * MAX_LINES
    assert "lines" in str(check_source(long, "effect")[0])
    big = HEADER + "#" + "x" * MAX_BYTES + "\n"
    assert "bytes" in str(check_source(big, "effect")[0])
    assert "bytes" in str(check_source(big.encode(), "effect")[0])
    nested = HEADER + "x = " + "[" * 120 + "1" + "]" * 120 + "\n"
    assert check_source(nested, "effect")


def test_garbage_inputs_fail_cleanly():
    assert "UTF-8" in str(check_source(b"\xff\xfe", "effect")[0])
    assert "NUL" in str(check_source("API = 1\x00", "effect")[0])
    assert "syntax error" in str(check_source("def (:", "effect")[0])


def test_allowlist_matches_the_image_harness():
    """The host checker and fxhost's runtime import guard allow exactly the same modules (what the image has)."""
    harness = Path(__file__).resolve().parents[2] / "container" / "fx" / "fxhost.py"
    tree = ast.parse(harness.read_text())
    value = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "ALLOWED_IMPORTS" for t in n.targets))
    assert set(ast.literal_eval(value.args[0])) == set(ALLOWED_IMPORTS)
    requirements = (harness.parent / "requirements.txt").read_text()
    assert set(re.findall(r"^([a-z0-9-]+)==", requirements, re.M)) == {"numpy", "opencv-python-headless"}
