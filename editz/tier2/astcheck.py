"""G0 for Tier 2: the static check of an agent-written processor.py (spec §11.4), stdlib `ast` only (binary-safe).

This runs on the host before anything runs in the sandbox. It is a whitelist: only the imports the editz-fx image
has, no file/process/network/introspection names, no dunders, no frame or code object attributes, and size caps.
The container remains the security boundary; fxhost's restricted builtins and audit hook are the second layer.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass

MAX_LINES = 400
MAX_BYTES = 32 * 1024
MAX_NODES = 20000
MAX_DEPTH = 64
API = 1
ALLOWED_IMPORTS = frozenset({"numpy", "cv2", "math", "functools", "itertools"})
DENIED_NAMES = frozenset({
    "open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "getattr", "setattr", "delattr",
    "hasattr", "input", "breakpoint", "help", "memoryview", "type", "object", "super", "dir", "id", "format",
    "classmethod", "staticmethod", "property", "exit", "quit", "copyright", "credits", "license", "bytearray",
    "bytes", "callable", "chr", "ord", "hash", "aiter", "anext", "ascii", "bin", "hex", "oct",
    "os", "sys", "subprocess", "socket", "ctypes", "pickle", "marshal", "importlib", "builtins", "io", "shutil",
    "pathlib", "tempfile", "signal", "resource", "threading", "multiprocessing", "asyncio", "gc", "inspect",
})
# numpy / cv2 / generic attributes that read or write files, reach native memory, change process state or walk
# frames and code objects.
DENIED_ATTRS = frozenset({
    # numpy file I/O and native access
    "load", "loads", "save", "savez", "savez_compressed", "savetxt", "loadtxt", "genfromtxt", "fromfile", "tofile",
    "fromregex", "memmap", "open_memmap", "DataSource", "lib", "ctypeslib", "ctypes", "distutils", "f2py",
    "testing", "show_config", "dump", "dumps", "frombuffer", "from_dlpack", "__array_interface__",
    "seterrcall", "setbufsize", "set_printoptions",
    # cv2 file, device, network and global-state calls
    "imread", "imreadmulti", "imreadanimation", "imwrite", "imwritemulti", "imwriteanimation", "imdecode",
    "imdecodemulti", "imencode", "haveImageReader", "haveImageWriter", "VideoCapture", "VideoWriter", "dnn",
    "dnn_superres", "FileStorage", "CascadeClassifier", "HOGDescriptor", "samples", "utils", "ocl", "cuda",
    "setNumThreads", "setUseOptimized", "setRNGSeed", "theRNG", "imshow", "namedWindow", "waitKey", "destroyAllWindows",
    "startWindowThread", "setLogLevel", "redirectError", "readOpticalFlow", "writeOpticalFlow", "face", "text",
    "gapi", "ml", "Algorithm", "read", "write", "save", "setBreakOnError", "getBuildInformation",
    # frames, code objects, generators, tracebacks
    "gi_frame", "gi_code", "gi_yieldfrom", "gi_running", "gi_suspended", "cr_frame", "cr_code", "cr_await",
    "cr_origin", "ag_frame", "ag_code", "ag_await", "f_back", "f_globals", "f_locals", "f_builtins", "f_code",
    "f_trace", "f_lineno", "tb_frame", "tb_next", "func_globals", "func_code", "format", "format_map", "mro",
    "stride_tricks", "as_strided",
})
DUNDER = re.compile(r"__[A-Za-z0-9_]+__")
INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")


@dataclass(frozen=True)
class Finding:
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}"


class Tier2StaticError(ValueError):
    def __init__(self, findings: list[Finding]):
        self.findings = findings
        super().__init__("; ".join(str(f) for f in findings[:12]) + (" ..." if len(findings) > 12 else ""))


def _depth(node: ast.AST, limit: int) -> int:
    best, stack = 0, [(node, 1)]
    while stack:
        current, depth = stack.pop()
        best = max(best, depth)
        if best > limit:
            return best
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(current))
    return best


def check_source(source: str | bytes, kind: str) -> list[Finding]:
    """All findings for one processor (empty = static pass). kind: effect | filter | transition."""
    if isinstance(source, bytes):
        if len(source) > MAX_BYTES:
            return [Finding(0, f"processor.py is {len(source)} bytes; the cap is {MAX_BYTES}")]
        try:
            source = source.decode("utf-8")
        except UnicodeDecodeError:
            return [Finding(0, "processor.py must be UTF-8")]
    raw = source.encode("utf-8")
    if len(raw) > MAX_BYTES:
        return [Finding(0, f"processor.py is {len(raw)} bytes; the cap is {MAX_BYTES}")]
    lines = source.splitlines()
    if len(lines) > MAX_LINES:
        return [Finding(0, f"processor.py has {len(lines)} lines; the cap is {MAX_LINES}")]
    if "\x00" in source:
        return [Finding(0, "processor.py contains a NUL byte")]
    findings = [Finding(n, "invisible or bidirectional control character") for n, line in enumerate(lines, 1)
                if INVISIBLE.search(line)]
    try:
        tree = ast.parse(source, filename="processor.py", feature_version=(3, 12))
    except (SyntaxError, ValueError, MemoryError, RecursionError) as exc:
        return findings + [Finding(getattr(exc, "lineno", 0) or 0, f"syntax error: {exc}"[:300])]
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        return findings + [Finding(0, f"processor.py has {len(nodes)} syntax nodes; the cap is {MAX_NODES}")]
    if _depth(tree, MAX_DEPTH) > MAX_DEPTH:
        return findings + [Finding(0, f"processor.py nests deeper than {MAX_DEPTH}")]
    for node in nodes:
        findings.extend(_check_node(node))
    findings.extend(_check_api(tree, kind))
    return sorted(set(findings), key=lambda f: (f.line, f.message))


def check_processor(source: str | bytes, kind: str) -> None:
    findings = check_source(source, kind)
    if findings:
        raise Tier2StaticError(findings)


def _module_ok(dotted: str) -> bool:
    """numpy.fft is fine; numpy.lib.stride_tricks, numpy.testing or numpy._core are not."""
    return all(part not in DENIED_ATTRS and not part.startswith("_") for part in dotted.split(".")[1:])


def _line(node: ast.AST) -> int:
    return getattr(node, "lineno", 0) or 0


def _check_node(node: ast.AST) -> list[Finding]:
    out = []
    line = _line(node)
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.split(".")[0] not in ALLOWED_IMPORTS or not _module_ok(alias.name):
                out.append(Finding(line, f"import {alias.name} is not allowed (allowed: "
                                         f"{', '.join(sorted(ALLOWED_IMPORTS))})"))
            if alias.asname and (alias.asname in DENIED_NAMES or DUNDER.fullmatch(alias.asname)):
                out.append(Finding(line, f"import alias {alias.asname} is not allowed"))
    elif isinstance(node, ast.ImportFrom):
        if (node.level or not node.module or node.module.split(".")[0] not in ALLOWED_IMPORTS
                or not _module_ok(node.module)):
            out.append(Finding(line, f"from {'.' * node.level}{node.module or ''} import is not allowed"))
        for alias in node.names:
            if alias.name == "*":
                out.append(Finding(line, "star imports are not allowed"))
            elif alias.name in DENIED_ATTRS or alias.name in DENIED_NAMES or DUNDER.fullmatch(alias.name):
                out.append(Finding(line, f"importing {alias.name} is not allowed"))
            if alias.asname and (alias.asname in DENIED_NAMES or DUNDER.fullmatch(alias.asname)):
                out.append(Finding(line, f"import alias {alias.asname} is not allowed"))
    elif isinstance(node, ast.Name):
        if node.id in DENIED_NAMES:
            out.append(Finding(line, f"the name {node.id} is not allowed"))
        elif node.id.startswith("__") or node.id.endswith("__"):
            out.append(Finding(line, f"dunder name {node.id} is not allowed"))
    elif isinstance(node, ast.Attribute):
        if node.attr.startswith("_"):
            out.append(Finding(line, f"private or dunder attribute .{node.attr} is not allowed"))
        elif node.attr in DENIED_ATTRS or node.attr.startswith("co_"):
            out.append(Finding(line, f"attribute .{node.attr} is not allowed"))
    elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        text = node.value.decode("latin-1") if isinstance(node.value, bytes) else node.value
        if DUNDER.search(text) or "__" in text:
            out.append(Finding(line, "string literals may not name dunders"))
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        if node.name.startswith("__"):
            out.append(Finding(line, f"dunder definition {node.name} is not allowed"))
        if node.name in DENIED_NAMES:
            out.append(Finding(line, f"defining {node.name} is not allowed"))
        if isinstance(node, ast.ClassDef) and (node.keywords or node.decorator_list):
            out.append(Finding(line, "class keywords (metaclass) and class decorators are not allowed"))
        if isinstance(node, ast.AsyncFunctionDef):
            out.append(Finding(line, "async functions are not allowed"))
    elif isinstance(node, ast.arg):
        if node.arg in DENIED_NAMES or node.arg.startswith("__"):
            out.append(Finding(line, f"parameter name {node.arg} is not allowed"))
    elif isinstance(node, (ast.Global, ast.Nonlocal)):
        bad = [n for n in node.names if n in DENIED_NAMES or n.startswith("__")]
        if bad:
            out.append(Finding(line, f"global/nonlocal {', '.join(bad)} is not allowed"))
    elif isinstance(node, (ast.AsyncFor, ast.AsyncWith, ast.Await)):
        out.append(Finding(line, "async code is not allowed"))
    elif isinstance(node, ast.keyword) and node.arg and (node.arg.startswith("__") or node.arg in DENIED_NAMES):
        out.append(Finding(line, f"keyword {node.arg} is not allowed"))
    elif isinstance(node, ast.alias):
        pass
    elif isinstance(node, (ast.MatchClass, ast.MatchMapping)):
        out.append(Finding(line, "class and mapping patterns are not allowed"))
    return out


def _check_api(tree: ast.Module, kind: str) -> list[Finding]:
    entry = "transition" if kind == "transition" else "process"
    arity = 3 if kind == "transition" else 2
    api = [n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "API"
                                                                     for t in n.targets)]
    out = []
    if len(api) != 1 or not (isinstance(api[0].value, ast.Constant) and api[0].value.value == API
                             and type(api[0].value.value) is int):
        out.append(Finding(0, f"processor.py must set API = {API} exactly once at the top level"))
    defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == entry]
    if len(defs) != 1:
        signature = "transition(a, b, ctx)" if kind == "transition" else "process(frames, ctx)"
        out.append(Finding(0, f"a {kind} processor must define {signature} once at the top level"))
    elif len(defs[0].args.args) != arity or defs[0].args.vararg or defs[0].args.kwarg:
        out.append(Finding(defs[0].lineno, f"{entry} must take exactly {arity} positional parameters"))
    return out
