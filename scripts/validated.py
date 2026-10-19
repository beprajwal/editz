#!/usr/bin/env python3
"""The validation manifest of a local release (dist/validated.json): only what was built AND smoke-tested.

  validated.py make <ci-local results.json> <dist dir> <tag> [--require macos-arm64,linux-arm64]
      checks the results (clean tree, every step ok, wheel/sdist/tarballs/sha256 present and matching) and writes
      <dist>/validated.json; exits 1 with the reasons if anything is missing or failed.
  validated.py verify <manifest> <tag>  re-check everything on disk against the manifest (identity, names, sha256 of
                                        every artifact and its sidecar); the publishers run it before ANY upload
  validated.py platforms <manifest>     one validated platform per line
  validated.py get <manifest> <key>     a top-level key (version, tag, sha)
  validated.py sha256 <manifest> <platform>
"""
import hashlib
import json
import sys
from pathlib import Path

KNOWN = ("macos-arm64", "linux-arm64", "linux-x86_64")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make(results_path: str, dist: str, tag: str, require: list[str]) -> int:
    problems: list[str] = []
    results = json.loads(Path(results_path).read_text())
    dist_dir = Path(dist)
    version = tag.removeprefix("v")
    if results.get("dirty"):
        problems.append("the local CI run was made on a dirty tree")
    for step in results.get("steps", []):
        if step["status"] != "ok":
            problems.append(f"{step['kind']} {step['name']}: {step['status']} ({step['detail']})")
    names = {(s["kind"], s["name"]) for s in results.get("steps", [])}
    for needed in (("check", "shellcheck"),):
        if needed not in names:
            problems.append(f"missing local CI step: {needed[1]}")
    suites = [s["name"] for s in results.get("steps", []) if s["kind"] == "suite"]
    for family in ("macos", "linux"):
        for variant in ("core", "agents"):
            if not any(n.startswith(family) and n.endswith("-" + variant) for n in suites):
                problems.append(f"missing {family} {variant} test suite result")
    wheel = dist_dir / f"editz-{version}-py3-none-any.whl"
    sdist = dist_dir / f"editz-{version}.tar.gz"
    for f in (wheel, sdist):
        if not f.is_file():
            problems.append(f"missing {f.name}")
    artifacts = []
    for step in results.get("steps", []):
        if step["kind"] != "binary":
            continue
        platform, name, expected = step["name"], step["detail"], step["extra"]
        tarball = dist_dir / name
        if platform not in KNOWN:
            problems.append(f"unknown binary platform {platform}")
        elif not tarball.is_file() or not (dist_dir / f"{name}.sha256").is_file():
            problems.append(f"missing {name} or its .sha256 in {dist_dir}")
        elif not name.startswith(f"editz-{tag}-{platform}"):
            problems.append(f"{name} is not a {tag} {platform} artifact")
        elif sha256(tarball) != expected or (dist_dir / f"{name}.sha256").read_text().split()[0] != expected:
            problems.append(f"{name}: sha256 differs from the smoke-tested build")
        else:
            artifacts.append({"platform": platform, "file": name, "sha256": expected, "smoke": "ok"})
    have = {a["platform"] for a in artifacts}
    for platform in require:
        if platform not in have:
            problems.append(f"required platform {platform} has no validated binary")
    if not artifacts:
        problems.append("no validated binary at all")
    if problems:
        print("validation FAILED:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    manifest = {"version": version, "tag": tag, "sha": results["sha"], "wheel": wheel.name, "sdist": sdist.name,
                "artifacts": artifacts, "steps": results["steps"], "when": results.get("when")}
    (dist_dir / "validated.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"validated {tag}: {', '.join(sorted(have))}")
    return 0


def verify(manifest_path: str, tag: str) -> int:
    path = Path(manifest_path).resolve()
    problems: list[str] = []
    try:
        manifest = json.loads(path.read_text())
        artifacts = manifest["artifacts"]
        dist = path.parent
        version = tag.removeprefix("v")
        if manifest.get("tag") != tag or manifest.get("version") != version:
            problems.append(f"the manifest is for {manifest.get('tag')} ({manifest.get('version')}), not {tag}")
        for key, expected in (("wheel", f"editz-{version}-py3-none-any.whl"), ("sdist", f"editz-{version}.tar.gz")):
            if manifest.get(key) != expected or not (dist / expected).is_file():
                problems.append(f"{key}: expected {expected} next to the manifest")
        if not artifacts:
            problems.append("the manifest lists no artifacts")
        for a in artifacts:
            platform, name, want = a["platform"], a["file"], a["sha256"]
            if platform not in KNOWN or name != f"editz-{tag}-{platform}.tar.gz":
                problems.append(f"{name}: not the canonical {tag} {platform} artifact name")
                continue
            tarball, sidecar = dist / name, dist / f"{name}.sha256"
            if not tarball.is_file() or not sidecar.is_file():
                problems.append(f"{name} or its .sha256 is missing")
                continue
            if sha256(tarball) != want:
                problems.append(f"{name}: its bytes differ from the validated build (sha256 mismatch with the manifest)")
            elif (sidecar.read_text().split() or [""])[0] != want:
                problems.append(f"{name}.sha256 disagrees with the manifest")
    except (OSError, ValueError, KeyError, TypeError) as e:
        problems.append(f"unreadable or malformed manifest: {e}")
    if problems:
        print("manifest verification FAILED:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "verify":
        return verify(argv[1], argv[2])
    if len(argv) >= 2 and argv[0] == "make" and len(argv) >= 4:
        require = argv[argv.index("--require") + 1].split(",") if "--require" in argv else []
        return make(argv[1], argv[2], argv[3], [r for r in require if r])
    if len(argv) == 2 and argv[0] == "platforms":
        for a in json.loads(Path(argv[1]).read_text())["artifacts"]:
            print(a["platform"])
        return 0
    if len(argv) == 3 and argv[0] == "get":
        print(json.loads(Path(argv[1]).read_text())[argv[2]])
        return 0
    if len(argv) == 3 and argv[0] == "sha256":
        for a in json.loads(Path(argv[1]).read_text())["artifacts"]:
            if a["platform"] == argv[2]:
                print(a["sha256"])
                return 0
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
