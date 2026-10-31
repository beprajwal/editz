# Tier 2 sandbox (`editz-fx`)

Tier 2 assets are effects, filters and transitions written as Python/NumPy by an agent when the Tier 1 graph DSL
can't express the idea (pixel sorting, datamosh-style smears, particle systems). That code runs **only** inside the
local `editz-fx` image. It never runs on the host, in the editz process, in the standalone binary or in the SDK
image. Spec: [§11](superpowers/specs/2026-10-20-generative-library-design.md#11-tier-2-sandboxed-python-processors).

```bash
editz build-image --fx    # builds editz-fx:1 natively (arm64 on Apple silicon, amd64 on x86_64), then runs the selftest
editz doctor              # Tier 2 runtime, image digest, selftest result
```

Tier 2 is off unless you opt in with `[fx] enabled = true` in `config.toml` or `editz run --tier2`. Without the
image, or with a failing selftest, Tier 2 assets are **unavailable**. They aren't offered to agents, and a plan that
names one fails with "needs `editz build-image --fx`". editz never falls back to running the code on the host.

## Runtimes and isolation

On macOS, `[fx] runtime = "auto"` uses apple/container when its service is running, else Docker (Colima, OrbStack,
Docker Desktop). On Linux it uses Docker, else Podman. `[fx] runtime` overrides the choice separately from `[sdk]`.

**Measured on 2026-10-31.** Each runtime was tested empirically with apple/container 1.5.0 (macOS 26.5, arm64) and
Docker 29.5 under Colima (macOS Virtualization.Framework, arm64). We ran `fxhost selftest` and the raw probes:
network, file writes, `/proc/self/status`, cgroup files, a fork loop and a memory hog.

| Control | apple/container 1.5.0 | Docker 29 (Colima) / Podman | How it was checked |
|---|---|---|---|
| No network | **enforced**: `--network none`, only `lo`, TCP gives `ENETUNREACH`, DNS fails | **enforced**: `--network none` | connect 1.1.1.1:53, `getaddrinfo`, `/sys/class/net` |
| Read-only root FS | **enforced**: `--read-only`, `EROFS` | **enforced**: `--read-only` | write to a world-writable dir in the image |
| Non-root user | **enforced**: `--user 65534:65534` (the image is also `USER 65534`) | **enforced** | `getuid()` |
| Capabilities | **enforced**: `--cap-drop ALL`, empty bounding set | **enforced** | `CapEff`/`CapBnd` = 0 |
| no-new-privileges | **no flag**: `NoNewPrivs 0`, mitigated, see below | **enforced**: `NoNewPrivs 1` | `/proc/self/status` |
| CPU limit | **enforced**: `--cpus` sets cgroup `cpu.max` (the VM also gets its own vCPUs) | **enforced** | `cpu.max` |
| Memory limit | **enforced**: `--memory` sets cgroup `memory.max` + VM RAM; OOM gives exit 137 | **enforced** (`--memory-swap` = memory) | `memory.max`, 64 MB allocation loop |
| Process limit | **no `--pids-limit`**: `--ulimit nproc=128:128` stops a fork loop at 127 | **enforced**: `--pids-limit 128` | fork loop |
| Read-only bind mounts | **enforced**: `readonly` mount option, `EROFS` | **enforced** | write to `/in` |
| tmpfs size | **enforced**: `--tmpfs /tmp:size=…` | **enforced** | `df /tmp` |
| Boundary | one lightweight VM per container | namespaces in the engine's VM (macOS) or the host kernel (Linux) | — |

**Verdict.** apple/container enforces every control Tier 2 requires (no network, read-only root, non-root user),
so **Tier 2 on macOS does not require Docker or Colima**. apple/container has two small differences:

- **Process limit.** There's no `--pids-limit`. `--ulimit nproc` (`RLIMIT_NPROC`) caps the sandbox user's
  processes instead, and each container is its own VM, so the cap applies only to that one user.
- **no-new-privileges.** There's no such flag. The image has no setuid or setgid binaries (they are stripped at
  build time), the capability bounding set is empty, and the root FS is read-only. Without capabilities, a setuid
  exec can't gain privileges.

Both runtimes pass the same selftest. The selftest also fails as it should when `--network none`, `--read-only` or
`--cap-drop ALL` is removed, or the user is root (`tests/tier2/test_tier2_sandbox.py`, sandbox marker).

**Colima and Docker Desktop.** They share only your home directory with their VM by default, so job folders live
under `${XDG_CACHE_HOME:-~/.cache}/editz/fx` (or the run folder, which is inside the project).

## The selftest

`fxhost selftest` runs in the real profile and must pass every check; otherwise Tier 2 is disabled:
`uid_nonroot`, `network_none`, `root_readonly`, `in_readonly`, `out_writable`, `caps_dropped`, `memory_limited`,
`cpu_limited`, `fork_limited`, `libraries` (numpy, cv2) and `harness_lockdown`. In `harness_lockdown`, after the
fxhost audit hook and rlimits are on, a socket, an `open` outside `/in`, `/out` and `/tmp`, a fork, `os.system` and
a ctypes load are all blocked. The host also checks that `/in` wasn't changed and that the `/out` write arrived.
The result is cached per runtime, image digest and profile for a day. `editz doctor` and `editz build-image --fx`
refresh it.

## The run profile

```bash
# apple/container
container run --rm --name editz-fx-<id> --network none --read-only --user 65534:65534 --cap-drop ALL \
  --cpus 2 --memory 2g --ulimit nproc=128:128 --tmpfs /tmp:size=256m \
  --mount type=bind,source=<job>/in,target=/in,readonly --mount type=bind,source=<job>/code,target=/code,readonly \
  --mount type=bind,source=<job>/out,target=/out editz-fx:1 run --job /in/job.json
# docker / podman: the same, plus
#   --memory-swap 2g --pids-limit 128 --security-opt no-new-privileges --ipc none
#   --tmpfs /tmp:rw,noexec,nosuid,nodev,size=256m
```

On a timeout, editz kills the container **by name** and then removes it. Signals sent to the `container run`
client don't reach an apple/container container (upstream #1941).

## The image

`container/fx/Containerfile` ships as a package resource, so `editz build-image --fx` works from a wheel or the
binary. It is built from `python:3.12-slim` pinned by its multi-arch index digest. It installs `numpy` and
`opencv-python-headless` from wheels pinned by hash (`--require-hashes --only-binary=:all:`). Then it removes pip,
setuptools and ensurepip, strips setuid/setgid bits and installs `fxhost`. The image runs as `65534:65534`, with
`OMP_NUM_THREADS=1` and `OPENBLAS_NUM_THREADS=1` for bit-exact determinism. It has no compilers, no pip and no
network tools. SciPy and scikit-image (named in the spec) are left out to keep the image minimal: OpenCV covers
filtering, morphology, optical flow and colour conversion.

## Authoring a Tier 2 asset

With Tier 2 on, the Crafter (and any role that owns effects, filters or transitions) can draft
`engine: "python"`. It must also give a `tier2_reason` (at most 300 characters) saying why no Tier 1 graph or
expression can express the idea. G10 visual QA sees that reason. A Tier 2 asset counts **double** against the
invention budget, so `--invent low` (one new asset) never allows one. The payload is `processor.py` (at most
400 lines and 32 KB), plus a `tier2.json` that editz writes:

```python
import numpy as np
import cv2

API = 1


def process(frames, ctx):  # effect / filter; a transition defines transition(a, b, ctx)
    # frames: uint8 [N<=48, H, W, 3] RGB, one chunk at a time, in order
    # ctx: params, rng (seeded per chunk), fps, t, progress, beat_phase, size, state (carried, <=64 MB),
    #      frame_index, frames, chunk
    return frames  # same shape; uint8, or finite floats (rounded and clipped)
```

- **G0 (static, on the host, stdlib `ast`).** Imports are limited to `numpy`, `cv2`, `math`, `functools` and
  `itertools`. Denied: file, process, network and introspection names; dunders, including in strings; frame and
  code attributes; `np.load`/`save`/`fromfile`/`memmap`/`lib`, and `cv2.imread`/`imwrite`/`VideoCapture`/`dnn`.
- **Previews.** Every preview runs twice in fresh sandboxes (G7). A processor whose two outputs differ fails as
  `nondeterministic`.
- **Validation (G1–G9).** The same gates as Tier 1. G9 uses the processor's own measured time, both scaled
  from the preview and measured directly at 1080×1920.
- **Failures.** They come back to the agent as
  `{gate, error_class: timeout|oom|exception|contract|ast|nondeterministic|unavailable, message, traceback_tail}`,
  with host paths scrubbed.

## Tier 2 in a reel

Every placement renders at the output size, keeps the frame count and rate exact (so the music, sfx and captions
built afterwards stay in sync) and is cached in `projects/<p>/cache/tier2/`. The cache key is the asset hash, the
params, the input clip's stamp and the geometry. The code is in `editz/tier2/reel.py`.

- **A clip effect or filter (in `effects.stack`).** The clip goes through three steps:
  1. Its timing, its native effects and any Tier 1 stack entries before the Tier 2 entry go through ffmpeg.
  2. The Tier 2 entry runs in the sandbox, streamed in 48-frame chunks.
  3. Any Tier 1 entries after it stay in compose's graph.
- **A transition.** Compose's join graph cuts the outgoing tail and the incoming head, `d` frames each. A first pass
  renders those two spans as extra outputs. The sandbox's `transition(a, b, ctx)` turns them into the `d`-frame
  span, which the final pass reads in place of the xfade. `ctx.clip_start_s` is the span's start in reel time.
- **A whole-reel filter.** Compose renders the video with the Tier 1 filters that come before the first Tier 2
  filter. The remaining filters then run in order over the whole video: the sandbox for Tier 2 ones, ffmpeg for
  Tier 1 ones. The result is re-encoded with compose's settings. A 30 s 1080×1920 reel needs about 6 GB of
  temporary chunks under `~/.cache/editz/fx`.

Tier 2 parameters cannot be keyframed in a plan.

**Disk.** Job folders under `~/.cache/editz/fx/jobs` are removed when their run ends, including on failure. Any left by a killed process are swept once they are 6 hours old. The lossless intermediates of a compose are removed as soon as its `video.mp4` is written, or when the compose fails. The render cache (`cache/tier2/` in each project) is held to `[fx] cache_mb` (default 4096); the least recently used renders are removed first.

**Cost at full size (#115).** G9 measures cost at 540×960 and scales the result to 1080×1920. That scaling underestimates processors whose kernels grow with the frame, such as a blur radius in `px@1080`, so validation also runs the costliest sample on 12 frames at 1080×1920. Every G9 sample is then held to whichever measurement is larger. The v0.10 demo effect measured 20–25 ms scaled but 49.7 ms at full size, so it now fails against the 40 ms effect cap.

## CI

`scripts/ci-local.sh --sandbox` builds `editz-fx` on every runtime that is up (apple/container on macOS; the Docker
or Podman engine, which is the Linux path) and runs `pytest -m sandbox` against each one. The sandbox tests cover
the selftest (including weakened profiles that must fail), the I/O contract, state carry, determinism, timeouts,
memory caps and a hostile-processor corpus that must fail closed even with the static check bypassed. The binary
smoke test checks that `doctor` reports Tier 2 without failing when no sandbox is available.
