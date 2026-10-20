# Authoring provenance and schema guides implementation plan

> **For agentic workers:** Use executing-plans inline for this approved bounded task. Parent coordinates review and commits; do not commit.

**Goal:** Record actual instruction/task provenance across runner reopen, and give each supported visual authoring kind working examples that obey its temporal contract.

**Architecture:** `library_tools` owns trusted provenance capture. A narrow hook after binding receives the complete AgentRequest or CallFile, hashes canonical `{system, text}` (text blocks only; image bytes excluded), and persists the strict Provenance beside the authoring session under a call-id digest. Reopened services read the same snapshot; MCP binds recompute the same hash from CallFile. Unknown runners remain null. The Colorist's controller-only baseline session copies its proposal call's prompt, runner and request fields. Existing immutable draft provenance is never rewritten. Examples are copyable `asset_draft` argument objects returned by the schema method, not claimed gate passes.

**Tech Stack:** Python standard library, Pydantic models, pytest and existing graph/xfade static compiler.

## Task 1: Exact prompt context and original intent

Files: `editz/agents/library_tools.py`, narrow hooks in `editz/agents/context.py` and `editz/agents/served.py`, baseline copying in `editz/agents/colorist.py`; tests in `tests/library/test_library_tools.py` and `tests/library/test_colorist_assets.py`.

- [x] Add failing tests: actual InteractiveRunner request → CallFile/ServedCall → draft has the exact text-context SHA, runner interactive, original request intent/brief, and stable metadata after another reopen. RoutedRunner's selected name is captured without constructing/probing a runner; unknown FakeRunner stays null. Changed system/task text changes the hash; image bytes do not. A Colorist baseline copies these fields while keeping its controller scope. Assert the final immutable draft has nonempty request text.
- [x] Run those tests and observe failures before implementation.
- [x] Implement the trusted capture using this interface and hash definition:

```python
def bind_provenance(ctx, bound, request):
    session = bound.state
    if not isinstance(session, AuthoringSession):
        return
    text = [block if isinstance(block, str) else block['text']
            for block in request.content
            if isinstance(block, str) or isinstance(block, dict) and 'text' in block]
    digest = hashlib.sha256(canonical_json({'system': request.system, 'text': text})).hexdigest()
```

`request.binding` supplies original bounded request intents when present; otherwise use the user's brief, then the actual task block. Collapse whitespace, remove control/surrogate/bidi characters, truncate the audit summary to 500 chars. Hash the original text unchanged. Infer runner only from an existing RoutedRunner.names selection or a known runner object's name, identifying SDK by its known class without importing optional dependencies. Persist a strict Provenance snapshot under `session_dir/provenance/<sha256(call_id)>.json` using the existing safe atomic helpers and session lock. The persisted snapshot must retain matching agent/project/run identity. If a reopened call has no runner object, preserve the snapshot's runner only when its actual prompt hash matches; do not infer from configured `auto`.

`RunContext.bound` invokes capture after assigning binding/scope, before returning the request. `ServedCall` invokes it after rebuilding the Bound from the CallFile. `session_for` loads the per-call snapshot before returning its service. `_baseline_session` copies proposal metadata from `_extra_session(ctx, 'colorist:'+key)` into its own origin/agent/project/run metadata. For truly unbound drafts, `_draft` uses the supplied description/title/name as request fallback rather than fabricating an exact prompt hash.
- [x] Run the focused tests plus Crafter/Colorist/MCP compatibility tests.

## Task 2: Validated worked examples and accurate prompt

Files: `editz/assetlib/authoring.py` schema method and a bounded examples helper; `editz/agents/prompts/colorist_look.md`; `tests/library/test_authoring.py`.

- [x] Add failing parameterized tests for transition graph/xfade, effect graph, filter graph and look graph/Look. Each schema returns three named examples with a copyable `draft` object; call the real static `draft` validator and assert no errors. Confirm look examples have no params and filter examples never read time/beat variables.
- [x] Return three xfade examples (linear dissolve, smoothstep dissolve, left-to-right soft wipe), graph transition wrappers around those expressions; three gentle time-aware effects (brightness envelope, saturation envelope, vignette envelope); three stateless filter examples (contrast, saturation, gentle blur); three static graph-look examples (contrast, warm shadows, mild red curve); and three legacy Look JSON examples (gentle contrast, warm shadows, modest saturation). Every example includes the actual strict graph fields, preserves frame shape, and avoids external files or executable text. Example note requires measured gates and controller QA before publication.

```python
payload = {'engine': 'graph', 'inputs': 1, 'frames': 'same',
           'nodes': [{'id': 'tone', 'filter': 'eq', 'params': {'contrast': 1.05}, 'in': ['in0']}],
           'out': 'tone'}
example = {'description': 'A gentle per-frame contrast lift.',
           'draft': {'kind': 'filter', 'engine': 'graph', 'name': 'gentle-contrast', 'payload': payload}}
```

- [x] Replace the incorrect Colorist time-varying filter guidance with: "For reusable stateless, per-frame stylisation choose filter. Filters cannot read time/beat variables or keep temporal state; temporal effects belong to the Crafter."
- [x] Run example tests then the focused integration suite; inspect diff and record exact results below. Parent regenerates prompt definitions and snapshots.

## Verification evidence

Nine initial provenance/examples regressions failed for missing metadata/examples, then passed. The focused authoring/controller suite passed 92 tests in 33.18s. Additional Codex model tests passed with the full library-tools/authoring subset: 45 tests in 2.39s. Effective model semantics: an existing CodexRunner override or the resolved routed Codex configuration is recorded; an unknown CLI default is null. Trusted call scope carries the effective model (including null) across MCP reopen. The prompt hash covers canonical original system + text blocks, excluding images; the 500-character summary collapses whitespace and removes control/bidi characters without changing the hashed text. A wider compatibility run initially had 116 passes and three stale pre-v0.7 fixture expectations (Director discovery tools and three baseline G10 calls); parent updated those fixtures. Final wider rerun passed all 121 tests in 58.32s: library tools, authoring, Colorist, Crafter, MCP server, bindings, interactive workflow and interactive state. `git diff --check` is clean. No commits were made.
