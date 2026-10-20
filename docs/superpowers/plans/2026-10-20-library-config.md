# Library configuration implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement these steps in order.

**Goal:** Configure the shared library and bounded authoring without changing existing paths.

**Architecture:** Keep validated configuration in `editz.config`. Resolve the library
path at call time so environment overrides work in both installed and checkout
execution. Relative configured paths follow existing repository-relative rules.

**Tech Stack:** Python, Pydantic, pytest.

## Task 1: Path precedence

Files: modify `editz/config.py`; create `tests/library/test_library_config.py`.

- [x] Add a failing test that asserts `EDITZ_LIBRARY` wins, followed by
  `[paths] library_dir`, `XDG_DATA_HOME/editz/library`, and `~/.local/share/editz/library`.
- [x] Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest -q tests/library/test_library_config.py`.
- [x] Add `library_dir: Path | None = None` to `PathsConfig` and:

```python
def library_root(cfg: Config) -> Path:
    env = os.environ.get("EDITZ_LIBRARY")
    if env:
        return Path(env).expanduser().resolve()
    if cfg.paths.library_dir is not None:
        return _repo_path(cfg.paths.library_dir, "library")
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/share"
    return base / "editz/library"
```

## Task 2: Invention and authoring limits

- [x] Test default `low`, default 5 GiB store cap, finite bounded authoring/cost
  values, unknown-key rejection, and configured `invent` exceeding `invent_max`.
- [x] Run the tests and confirm the new configuration is missing.
- [x] Add strict finite config models for authoring (`6` drafts, `12` previews,
  `4` seconds, `540x960`, `20` seconds timeout), budget (`3/2/0`, `.35` share),
  and cost (`120/40/40/25` ms, `2` reel seconds per source second).
- [x] Add `LibraryConfig` with `invent`, `invent_max`, `max_bytes`, `digest_limit`,
  `authoring`, `budget`, and `cost`; add `library: LibraryConfig = LibraryConfig()`
  to `Config`. Validate the two invention levels in an after model validator.
- [x] Run new tests and `tests/test_config.py`; then stage this bounded change
  with the store integration once that is reviewed.

Model fields use `Field` with explicit positive upper bounds and
`ConfigDict(extra="forbid", allow_inf_nan=False)`, matching existing config
coercion behavior while forbidding nonfinite numeric limits.
