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
