# Library Integration Review Corrections

**Goal:** Keep approved-use audit writes inside the owner library's size cap and make offline project review actions address their project overlay.

**Scope:** `store.py` only `record_use`; `review_page.py`; the `cli_library.py` review call; regression tests in `test_index.py` and `test_library_cli.py`. Parent owns dependency-rejection repair. No commits.

**Architecture:** Preserve owner-global use counts and existing locking. Check the exact persistent byte delta before writing the usage log. Pass the CLI project name into the offline page, shell-quote it, and include it on every copied review command. Refuse an overlay page without a supplied project scope.

**Stack:** Python stdlib, existing Typer CLI and pytest.

- [x] RED: add a near-cap approved-use test and a real overlay review-button CLI round trip.
- [x] Apply the bounded changes below.
- [x] GREEN: run index/store/CLI and checkpoint/compose/expansion regressions; inspect diff.

Near-cap regression:

```python
lib = library(tmp_path / "lib")
asset = lib.publish(*sample())
before = sum(p.stat().st_size for p in lib.root.rglob("*") if p.is_file())
lib.max_bytes = before + 1
with pytest.raises(ValueError, match="size cap"):
    lib.record_use(asset.ref, "approved-export")
assert lib.get(asset.ref).ref == asset.ref
assert not (lib.root / "uses.jsonl").exists()
```

Minimal store change immediately before `_write(path, data)`:

```python
total = sum(item.stat().st_size for item in _walk(owner))
if total + len(data) - len(raw) > self.max_bytes:
    raise LibraryError("library size cap exceeded by approved-uses audit")
```

Overlay regression creates `Project(... / "projects" / "demo")`, publishes an overlay-only asset, invokes `library review --project demo`, extracts its Favourite button's copied command with `html.unescape`, and invokes that exact command through `CliRunner`. It must succeed and mark only the overlay review favourite. A direct `write_review(overlay_library)` without project context must fail explicitly.

Minimal review API:

```python
def write_review(library, project_roots=(), *, project=None):
    if library.overlay is not None and not project:
        raise ValueError("project library review requires a project name")
    project_flag = " --project " + shlex.quote(project) if project else ""
    # Existing action commands append project_flag before HTML escaping.
```

CLI passes `write_review(lib, _roots(cfg), project=project)`. Global pages retain existing commands.

Verification:
`.venv/bin/python -m pytest tests/library/test_index.py tests/library/test_store.py tests/library/test_library_cli.py tests/library/test_asset_checkpoints.py tests/library/test_asset_compose.py tests/library/test_expansion.py -q --tb=short`

All three added regressions failed for the expected missing behavior before implementation. The verification command passed **57 tests in 2.84 seconds**. Independent scratch reproductions for the parent-owned dependency-rejection fix and the size-cap fix passed **2 tests in 0.41 seconds**. `git diff --check` passed. No commits were made.
