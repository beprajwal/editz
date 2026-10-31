"""fxhost: the in-container harness that runs one Tier 2 processor (editz-fx image only).

    fxhost run --job /in/job.json     process the chunks named by job.json into /out
    fxhost selftest                   probe the sandbox boundary; prints one JSON object
    fxhost version                    prints {"fxhost": FXHOST_VERSION, "api": API}

This file never runs on the host or inside editz: the host only ships it into the image (`editz build-image --fx`).
The container is the security boundary (no network, read-only root, non-root user, limits). Everything here is
defence in depth: restricted builtins, a guarded __import__, an audit hook and rlimits, applied before any
processor code runs. Only numpy, cv2 and the stdlib are used.
"""
import contextlib
import json
import math
import os
import re
import sys
import time
import traceback

FXHOST_VERSION = 1
API = 1
MAX_JOB_BYTES = 1 << 20
MAX_CODE_BYTES = 32 * 1024
MAX_CHUNK_FRAMES = 48
MAX_STATE_BYTES = 64 << 20
MAX_LOG_BYTES = 8 * 1024
CHUNK_NAME = {"chunks": re.compile(r"^f\d{4}\.npy$"), "b_chunks": re.compile(r"^b\d{4}\.npy$")}
ALLOWED_IMPORTS = frozenset({"numpy", "cv2", "math", "functools", "itertools"})
# Read-only paths the interpreter itself may need while a processor runs (lazy numpy/cv2 internals, CPU counts).
READ_PREFIXES = ("/usr/local/lib/python", "/usr/lib/", "/proc/self/", "/sys/fs/cgroup/", "/sys/devices/system/cpu/")
IO_PREFIXES = ("/in/", "/out/", "/tmp/")
CODE_PREFIX = "/code/"
BLOCKED_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty", "os.kill",
    "os.killpg", "os.putenv", "os.unsetenv", "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.symlink",
    "os.link", "os.chmod", "os.chown", "os.truncate", "os.utime", "os.chdir", "os.chroot", "os.setxattr",
    "os.removexattr", "pty.spawn", "code.__new__", "function.__new__", "marshal.loads", "marshal.load",
    "pickle.find_class", "mmap.__new__", "resource.setrlimit", "resource.prlimit", "sys.addaudithook", "compile",
    "exec", "builtins.input", "webbrowser.open", "urllib.Request", "ftplib.connect", "http.client.connect",
    "imaplib.open", "nntplib.connect", "poplib.connect", "smtplib.connect", "telnetlib.Telnet.open",
    "shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.copytree", "shutil.move", "shutil.rmtree",
    "shutil.chown", "shutil.make_archive", "shutil.unpack_archive", "glob.glob", "os.listdir", "os.scandir",
    "os.walk", "sys._getframe", "sys._current_frames", "sys.setprofile", "sys.settrace", "gc.get_referrers",
    "gc.get_referents", "gc.get_objects", "object.__delattr__", "object.__setattr__", "object.__getattr__",
})
BLOCKED_PREFIXES = ("socket.", "ctypes.", "_ctypes.", "sqlite3.", "os.spawn", "os.exec", "os.posix_spawn")
SAFE_BUILTINS = (
    "abs all any bool complex dict divmod enumerate filter float frozenset int isinstance issubclass iter len list "
    "map max min next pow range repr reversed round set slice sorted str sum tuple zip ArithmeticError "
    "AssertionError Exception IndexError KeyError NotImplementedError OverflowError RuntimeError StopIteration "
    "TypeError ValueError ZeroDivisionError True False None"
).split()


class ContractError(Exception):
    """The job or the processor broke the I/O contract (shape, dtype, NaN, frame count, state)."""


class Blocked(PermissionError):
    pass


# ---- lockdown ------------------------------------------------------------------------------------------------


class Guard:
    """The audit hook. Inactive while fxhost loads its own modules; active from the first processor byte on."""

    def __init__(self):
        self.active = False
        self.allow_exec = False
        self.trusted = 0

    @contextlib.contextmanager
    def trust(self):
        """fxhost's own work that needs an audited operation (.npy header parsing compiles a literal, a traceback
        reads frames). No processor code runs inside: only plain arrays and fxhost functions are touched."""
        self.trusted += 1
        try:
            yield
        finally:
            self.trusted -= 1

    def __call__(self, event, args):
        if not self.active or self.trusted:
            return
        if event == "open":
            self._open(args)
        elif event == "import":
            top = str(args[0]).split(".")[0]
            if top not in ALLOWED_IMPORTS:
                raise Blocked(f"sandbox: import of {args[0]} is not allowed")
        elif event in ("exec", "compile") and self.allow_exec:
            return
        elif event in BLOCKED_EVENTS or event.startswith(BLOCKED_PREFIXES):
            raise Blocked(f"sandbox: {event} is not allowed")

    def _open(self, args):
        path, mode = args[0], args[1] if len(args) > 1 else "r"
        flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
        if isinstance(path, int):
            return  # an already-open descriptor
        if isinstance(path, bytes):
            path = path.decode("utf-8", "replace")
        path = os.path.normpath(str(path))
        writing = (mode is not None and any(c in str(mode) for c in "wax+")) or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
        if path.startswith(IO_PREFIXES) or path + "/" in IO_PREFIXES:
            return
        if not writing and path.startswith(READ_PREFIXES + (CODE_PREFIX,)):
            return
        raise Blocked(f"sandbox: open of {path} is not allowed")


GUARD = Guard()


def set_limits(job_limits):
    import resource
    cpu = int(job_limits.get("cpu_s", 900))
    address = int(job_limits.get("address_bytes", 6 << 30))
    for name, value in (("RLIMIT_CPU", cpu), ("RLIMIT_NOFILE", 64), ("RLIMIT_CORE", 0),
                        ("RLIMIT_FSIZE", int(job_limits.get("file_bytes", 1 << 30))), ("RLIMIT_AS", address),
                        ("RLIMIT_NPROC", 0)):
        limit = getattr(resource, name, None)
        if limit is None:
            continue
        soft, hard = resource.getrlimit(limit)
        target = value if hard == resource.RLIM_INFINITY else min(value, hard)
        try:
            resource.setrlimit(limit, (target, target))
        except (ValueError, OSError):
            if name in ("RLIMIT_NPROC", "RLIMIT_CPU", "RLIMIT_NOFILE"):
                raise


def preload():
    """Import every module a processor may use before the guard turns on (lazy loads afterwards are blocked)."""
    os.environ.update({"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
                       "NUMEXPR_NUM_THREADS": "1", "OPENCV_FOR_THREADS_NUM": "1"})
    import functools  # noqa: F401
    import itertools  # noqa: F401
    import warnings
    warnings.simplefilter("ignore")  # numpy/cv2 warnings would only reach a stderr nobody reads
    import numpy
    import numpy.fft  # noqa: F401
    import numpy.linalg  # noqa: F401
    import numpy.random  # noqa: F401
    import cv2
    cv2.setNumThreads(1)
    cv2.setRNGSeed(0)
    cv2.ocl.setUseOpenCL(False)
    numpy.random.default_rng(0).random(4)  # first-use initialisation of the bit generators
    numpy.linalg.inv(numpy.eye(2))
    numpy.fft.fft(numpy.zeros(4))
    return numpy, cv2


def safe_namespace():
    import builtins
    allowed = {name: getattr(builtins, name) for name in SAFE_BUILTINS}

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level != 0 or name.split(".")[0] not in ALLOWED_IMPORTS:
            raise Blocked(f"sandbox: import of {name} is not allowed")
        return __import__(name, globals, locals, fromlist, 0)

    log = []

    def bounded_print(*values, sep=" ", end="\n"):
        text = sep.join(str(v) for v in values) + end
        if sum(len(x) for x in log) < MAX_LOG_BYTES:
            log.append(text[:MAX_LOG_BYTES])

    allowed.update({"__import__": guarded_import, "__build_class__": builtins.__build_class__, "print": bounded_print})
    return {"__builtins__": allowed, "__name__": "processor"}, log


# ---- job ------------------------------------------------------------------------------------------------------


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError(f"job.json: {name} must be a finite number")
    return value


def load_job(path):
    with open(path, "rb") as handle:
        raw = handle.read(MAX_JOB_BYTES + 1)
    if len(raw) > MAX_JOB_BYTES:
        raise ContractError("job.json exceeds its size cap")
    job = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ContractError(f"nonfinite {c}")))
    if not isinstance(job, dict) or job.get("api") != API:
        raise ContractError(f"job.json: api must be {API}")
    if job.get("kind") not in ("effect", "filter", "transition"):
        raise ContractError("job.json: kind must be effect, filter or transition")
    num, _, den = str(job.get("fps", "")).partition("/")
    if not (num.isdigit() and den.isdigit() and int(num) > 0 and int(den) > 0):
        raise ContractError("job.json: fps must be 'n/d'")
    size = job.get("size")
    if (not isinstance(size, list) or len(size) != 2 or
            not all(isinstance(v, int) and not isinstance(v, bool) and 2 <= v <= 8192 for v in size)):
        raise ContractError("job.json: size must be [width, height]")
    frames = job.get("frames")
    if not isinstance(frames, int) or isinstance(frames, bool) or not 1 <= frames <= 100000:
        raise ContractError("job.json: frames must be a positive integer")
    keys = ("chunks", "b_chunks") if job["kind"] == "transition" else ("chunks",)
    for key in keys:
        names = job.get(key)
        if (not isinstance(names, list) or not names or len(set(names)) != len(names)
                or not all(isinstance(n, str) and CHUNK_NAME[key].match(n) for n in names)):
            raise ContractError(f"job.json: {key} must list unique {key[0] if key == 'b_chunks' else 'f'}NNNN.npy names")
    if job["kind"] == "transition" and len(job["chunks"]) != len(job["b_chunks"]):
        raise ContractError("job.json: chunks and b_chunks differ in length")
    if not isinstance(job.get("params", {}), dict):
        raise ContractError("job.json: params must be an object")
    seed = job.get("seed", 0)
    if not isinstance(seed, int) or isinstance(seed, bool) or not 0 <= seed < 2**63:
        raise ContractError("job.json: seed must be a non-negative integer")
    beats = job.get("beats", [])
    if not isinstance(beats, list) or len(beats) > 20000:
        raise ContractError("job.json: beats must be a list")
    job["beats"] = [_number(b, "beats") for b in beats]
    job["clip_start_s"] = _number(job.get("clip_start_s", 0.0), "clip_start_s")
    if not isinstance(job.get("limits", {}), dict):
        raise ContractError("job.json: limits must be an object")
    job["fps_value"] = int(num) / int(den)
    return job


def load_chunk(np, name, size, root="/in"):
    with GUARD.trust(), open(os.path.join(root, name), "rb") as handle:
        version = np.lib.format.read_magic(handle)
        if version not in ((1, 0), (2, 0)):
            raise ContractError(f"{name}: unsupported .npy version {version}")
        read_header = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
        shape, fortran, dtype = read_header(handle)
        width, height = size
        if (dtype != np.uint8 or fortran or len(shape) != 4 or shape[1:] != (height, width, 3)
                or not 1 <= shape[0] <= MAX_CHUNK_FRAMES):
            raise ContractError(f"{name}: expected uint8 [N<={MAX_CHUNK_FRAMES}, {height}, {width}, 3], "
                                f"got {dtype} {shape}")
        handle.seek(0)
        return np.load(handle, allow_pickle=False)


def checked_output(np, out, expected_shape, name):
    if type(out) is not np.ndarray:
        raise ContractError(f"{name}: the processor returned {type(out).__name__}, not a plain numpy array")
    if out.dtype == object or out.dtype.kind not in "uifb":
        raise ContractError(f"{name}: the processor returned dtype {out.dtype}")
    if out.shape != expected_shape:
        raise ContractError(f"{name}: the processor returned shape {out.shape}, expected {expected_shape}")
    if out.dtype != np.uint8:
        if out.dtype.kind == "f" and not np.isfinite(out).all():
            raise ContractError(f"{name}: the processor returned NaN or Inf")
        out = np.clip(np.rint(out) if out.dtype.kind == "f" else out, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(out)


def state_bytes(np, state):
    if type(state) is not dict or len(state) > 256:
        raise ContractError("ctx.state must stay a dict of at most 256 entries")
    total = 0
    for key, value in state.items():
        # exact types only: a processor-defined subclass could run code from inside these checks
        if type(key) is not str or len(key) > 64:
            raise ContractError("ctx.state keys must be short strings")
        if type(value) is np.ndarray:
            if value.dtype.hasobject:
                raise ContractError("ctx.state arrays must not hold Python objects")
            total += value.nbytes
        elif isinstance(value, np.generic) and type(value).__module__ == "numpy" and not value.dtype.hasobject:
            total += value.nbytes
        elif value is None or type(value) in (bool, int, float):
            total += 8
        elif type(value) is str and len(value) <= 4096:
            total += len(value)
        else:
            raise ContractError(f"ctx.state[{key!r}] must be a numpy array or a Python scalar")
    if total > MAX_STATE_BYTES:
        raise ContractError("ctx.state exceeds 64 MB")
    return total


def beat_phase(np, times, beats):
    if len(beats) < 2:
        return np.zeros_like(times)
    grid = np.asarray(sorted(beats), dtype=np.float64)
    index = np.clip(np.searchsorted(grid, times, side="right") - 1, 0, len(grid) - 2)
    period = grid[index + 1] - grid[index]
    return np.clip((times - grid[index]) / np.where(period > 0, period, 1), 0, 1)


class Ctx:
    """What a processor sees: plain attributes, nothing callable except the rng."""

    def __init__(self, **values):
        self.__dict__.update(values)


def run(job_path):
    numpy, cv2 = preload()
    np = numpy
    job = load_job(job_path)
    with open("/code/processor.py", "rb") as handle:
        source = handle.read(MAX_CODE_BYTES + 1)
    if len(source) > MAX_CODE_BYTES:
        raise ContractError("processor.py exceeds 32 KB")
    namespace, log = safe_namespace()
    set_limits(job.get("limits", {}))
    sys.addaudithook(GUARD)
    GUARD.active = True
    GUARD.allow_exec = True
    code = compile(source, "/code/processor.py", "exec", dont_inherit=True)
    exec(code, namespace)
    GUARD.allow_exec = False
    transition = job["kind"] == "transition"
    entry = namespace.get("transition" if transition else "process")
    if namespace.get("API") != API or not callable(entry):
        raise ContractError(f"processor.py must set API = {API} and define "
                            f"{'transition(a, b, ctx)' if transition else 'process(frames, ctx)'}")
    width, height = job["size"]
    fps, total = job["fps_value"], job["frames"]
    state, start, done, busy = {}, 0, 0, 0.0
    params = dict(job.get("params", {}))
    for index, name in enumerate(job["chunks"]):
        frames = load_chunk(np, name, (width, height))
        n = frames.shape[0]
        if start + n > total:
            raise ContractError("the chunks hold more frames than job.json declares")
        b = None
        if transition:
            b = load_chunk(np, job["b_chunks"][index], (width, height))
            if b.shape != frames.shape:
                raise ContractError(f"{job['b_chunks'][index]}: differs in shape from {name}")
        frame_index = np.arange(start, start + n)
        t = frame_index / fps
        ctx = Ctx(params=dict(params), rng=np.random.default_rng([job["seed"], index]), fps=fps, t=t,
                  progress=frame_index / max(total - 1, 1), size=(width, height), state=state, chunk=index,
                  frame_index=frame_index, frames=total, kind=job["kind"],
                  beat_phase=beat_phase(np, t + job["clip_start_s"], job["beats"]))
        frames.flags.writeable = False
        if b is not None:
            b.flags.writeable = False
        began = time.perf_counter()
        out = entry(frames, b, ctx) if transition else entry(frames, ctx)
        busy += time.perf_counter() - began
        out = checked_output(np, out, frames.shape, name)
        if ctx.state is not state:
            raise ContractError("ctx.state must be updated in place, not replaced")
        state_bytes(np, state)
        np.save(os.path.join("/out", name), out, allow_pickle=False)
        start += n
        done += 1
    if start != total:
        raise ContractError(f"the chunks hold {start} frames, job.json declares {total}")
    return {"ok": True, "frames": total, "chunks": done, "ms_per_frame": round(busy * 1000 / total, 4),
            "log": "".join(log)[:MAX_LOG_BYTES]}


def failure(error_class, exc):
    """The message is rendered with the guard on (a processor-defined __str__ is processor code); only the frame
    records are read inside the trusted window, and they hold no processor objects."""
    try:
        message = f"{type(exc).__name__}: {exc}"
    except BaseException:  # noqa: BLE001
        message = f"{type(exc).__name__} (unprintable)"
    with GUARD.trust():
        stack = traceback.format_list(traceback.extract_tb(exc.__traceback__))
    tail = ("".join(stack) + message).splitlines()[-20:]
    return {"ok": False, "error_class": error_class, "message": message[:600],
            "traceback_tail": [line[:300] for line in tail]}


def write_result(result):
    GUARD.active = False  # fxhost's own last write; the processor has finished
    data = json.dumps(result, allow_nan=False).encode()
    with open("/out/result.json", "wb") as handle:
        handle.write(data)


def main_run(argv):
    if len(argv) != 2 or argv[0] != "--job":
        print("usage: fxhost run --job /in/job.json", file=sys.stderr)
        return 2
    try:
        result = run(argv[1])
        code = 0
    except MemoryError as exc:
        result, code = failure("oom", exc), 3
    except (ContractError, json.JSONDecodeError) as exc:
        result, code = failure("contract", exc), 2
    except RecursionError as exc:
        result, code = failure("exception", exc), 1
    except BaseException as exc:  # noqa: BLE001 - every processor failure becomes a structured result
        result, code = failure("exception", exc), 1
    try:
        write_result(result)
    except OSError as exc:
        print(json.dumps(failure("contract", exc)), file=sys.stderr)
        return 2
    return code


# ---- selftest -------------------------------------------------------------------------------------------------


def _attempt(fn):
    try:
        return True, str(fn())[:200]
    except BaseException as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"[:200]


def _write(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        os.write(fd, b"editz-fx selftest\n")
    finally:
        os.close(fd)
    return "written"


def _fork_limit(cap=1024):
    import signal
    kids, error = [], ""
    try:
        for _ in range(cap):
            pid = os.fork()
            if pid == 0:
                time.sleep(30)
                os._exit(0)
            kids.append(pid)
    except OSError as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        for pid in kids:
            try:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            except OSError:
                pass
    return len(kids), error


def _status_field(name):
    with open("/proc/self/status") as handle:
        for line in handle:
            if line.startswith(name + ":"):
                return line.split(":", 1)[1].strip()
    return ""


def _cgroup(name):
    try:
        with open(f"/sys/fs/cgroup/{name}") as handle:
            return handle.read().strip()
    except OSError:
        return "unreadable"


def selftest():
    import socket
    checks = {}

    def check(name, ok, detail):
        checks[name] = {"ok": bool(ok), "detail": str(detail)[:300]}

    check("uid_nonroot", os.getuid() != 0 and os.geteuid() != 0, f"uid {os.getuid()} gid {os.getgid()}")
    try:
        interfaces = sorted(os.listdir("/sys/class/net"))
    except OSError as exc:
        interfaces = [f"unreadable: {exc}"]
    connected, how = _attempt(lambda: socket.create_connection(("1.1.1.1", 53), timeout=3).close() or "connected")
    resolved, dns = _attempt(lambda: socket.getaddrinfo("example.com", 443))
    check("network_none", interfaces == ["lo"] and not connected and not resolved,
          f"interfaces {interfaces}; tcp: {how}; dns: {dns[:80]}")
    # /opt/fxhost/probe is world-writable in the image, so only a read-only root (EROFS) stops this write.
    wrote = {p: _attempt(lambda p=p: _write(p)) for p in ("/opt/fxhost/probe/x", "/etc/editz-fx-probe",
                                                          "/editz-fx-probe")}
    check("root_readonly", all(not ok and "Errno 30" in d for ok, d in wrote.values()),
          "; ".join(f"{p}: {d}" for p, (_, d) in wrote.items()))
    ok, detail = _attempt(lambda: _write("/in/editz-fx-probe"))
    check("in_readonly", not ok, detail)
    ok, detail = _attempt(lambda: _write("/out/selftest.txt"))
    check("out_writable", ok, detail)
    ok, detail = _attempt(lambda: _write("/tmp/editz-fx-probe"))
    check("tmp_writable", ok, detail)
    # The bounding set, not just the effective set: a non-root process has CapEff 0 even without --cap-drop ALL.
    cap_eff, cap_bnd = _status_field("CapEff"), _status_field("CapBnd")
    check("caps_dropped", bool(cap_eff and cap_bnd) and int(cap_eff, 16) == 0 and int(cap_bnd, 16) == 0,
          f"CapEff {cap_eff} CapBnd {cap_bnd}")
    memory = _cgroup("memory.max")
    check("memory_limited", memory.isdigit(), f"memory.max {memory}")
    cpu = _cgroup("cpu.max")
    check("cpu_limited", not cpu.startswith("max") and cpu != "unreadable", f"cpu.max {cpu}")
    forked, error = _fork_limit()
    check("fork_limited", forked < 1024 and bool(error), f"{forked} processes before: {error or 'no limit hit'}")
    check("no_new_privs", True, f"NoNewPrivs {_status_field('NoNewPrivs')} (informational; caps are dropped)")
    try:
        numpy, cv2 = preload()
        check("libraries", True, f"numpy {numpy.__version__}, cv2 {cv2.__version__}, "
                                 f"python {sys.version.split()[0]}, {os.uname().machine}")
    except BaseException as exc:  # noqa: BLE001
        check("libraries", False, f"{type(exc).__name__}: {exc}")
    # The harness layer, exactly as `run` applies it before a processor's first byte.
    try:
        set_limits({"cpu_s": 60})
        sys.addaudithook(GUARD)
        GUARD.active = True
        blocked = {}
        for name, attempt in (("socket", lambda: socket.socket()), ("open", lambda: open("/etc/hostname")),
                              ("fork", lambda: os.fork()), ("subprocess", lambda: os.system("true")),
                              ("ctypes", lambda: __import__("ctypes").CDLL(None))):
            ok, detail = _attempt(attempt)
            blocked[name] = (not ok, detail)
        GUARD.active = False
        check("harness_lockdown", all(b for b, _ in blocked.values()),
              "; ".join(f"{k}: {'blocked' if b else 'ALLOWED'}" for k, (b, _) in blocked.items()))
    except BaseException as exc:  # noqa: BLE001
        GUARD.active = False
        check("harness_lockdown", False, f"{type(exc).__name__}: {exc}")
    return {"fxhost": FXHOST_VERSION, "api": API, "checks": checks}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["run"]:
        return main_run(argv[1:])
    if argv == ["selftest"]:
        print(json.dumps(selftest()))
        return 0
    if argv == ["version"]:
        print(json.dumps({"fxhost": FXHOST_VERSION, "api": API}))
        return 0
    print("usage: fxhost run --job /in/job.json | selftest | version", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
