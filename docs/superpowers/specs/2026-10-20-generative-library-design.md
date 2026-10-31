# editz — Generative, Additive Asset Library

**Date:** 2026-10-20  
**Status:** Approved by the owner on 2026-10-20 (decisions in §17); implementation tracked in milestones v0.7.0–v0.11.0  
**Builds on:** [`2026-10-18-editz-design.md`](2026-10-18-editz-design.md), main at v0.5.0  
**Milestones proposed:** v0.7.0 → v0.11.0 (v0.6.0 stays "real-world validation & tuning")

## 1. Goal

Make editz **additive**: agents can make new transitions, effects, filters, looks, graphics, text styles, sounds, edit recipes, reel formats and even new agent roles while making a reel. Each new thing is saved to a shared library straight away, so later runs can reuse it. The owner reviews the library later.

> "I want the whole mechanism to be as dynamic as possible and as additive as possible … the agent/runtime
> should be able to craft new things: new effects, new transitions, new filters, new concepts and ideas, and
> build videos." (owner)

These owner decisions are binding:

1. **Tiered trust.** Tier 1 is declarative recipes. Tier 2 is sandboxed Python/NumPy, used only when Tier 1 can't express the idea. Nothing an agent writes runs on the host.
2. **Auto-add, review later.** Validated creations are added to a global library at once, with a manifest, previews and validation results. The owner can favourite, keep, reject or delete them later. A rejected asset is never offered again. Every asset is immutable and identified by its hash.
3. **Concepts.** Edit recipes, reel formats, new agent roles, and synthesised sound design.
4. **Spec first.** Agents build it in milestones, through PRs.

### Goals

- **One asset model for ten kinds.** One manifest, one store, one set of library tools, one review flow.
- **Agents can author assets inside a run.** The loop is draft → preview → self-critique → refine, under hard budget caps.
- **Validation gates assets for reuse.** Only an asset that renders, keeps frame count and sync, is deterministic and runs within its cost budget is offered to later runs.
- **Plans reference assets by `name@version` plus params.** Recipes and formats expand deterministically into today's timeline primitives (clips, speed segments, transitions, effects, cues, graphics, ducks), so compose, export and QA keep working on what they understand today.
- **The same behaviour on macOS and Linux.** This covers the standalone binary, apple/container, Docker and Podman.

### Non-goals

- Arbitrary ffmpeg filtergraph strings from agents. Agents send structured JSON; editz writes the graph.
- Running agent-written code on the host, in the editz process, or in the MediaSDK image.
- Asset generation with ML models (diffusion, neural style transfer), and voice/TTS.
- A hosted or shared marketplace. Import and export of packs are file-based and local.
- Changing MediaSDK stitching, the camera contract or the two-checkpoint flow.
- Live in-browser editing in the review page. The page is static; actions happen through the CLI.

## 2. What exists today (and becomes the first library content)

| Area | Today (v0.5.0) | Becomes |
|---|---|---|
| Looks | `luts/<name>.cube` + `.json` (`editz/library.py`, `looks.py`, `lut.py`): `Look` params baked through a HALD CLUT, sha-checked, flock'd, deduplicated by table distance | kind `look`, Tier 1. The existing bake becomes its renderer |
| Graphics | SVG templates + manifest (`graphics.py`), `svgsafe.sanitize` whitelist, resvg, `{{expr}}` mini-language, `[paths] graphics_dir` | kind `graphic`, Tier 1. The sanitiser is unchanged |
| Transitions | `Transition.type` literal: cut/dissolve/slide/zoom/blur (xfade) + 360 `whip` (`transitions.py`), centred on the cut, frame-exact | kind `transition`. The built-ins are seeded as `builtin` assets, and the whip stays a native primitive |
| Effects | `Effects` model: push_in, vignette_pulse, flash, glow, grain (`effects.py`) | kinds `effect` / `filter`. The built-ins are seeded |
| Kinetic text | `CueStyle.animation` literals, ASS override tags (`ass.py`) | kind `text-style` |
| Audio | music bed, ducks, two-pass loudness + oversampled limiter to −14 LUFS / −1 dBTP (`audio.py`) | the sound bus mixes into the same master chain |
| Agents | 5 roles, bindings (`binding.py`), prompts, `editz mcp-serve`, `export-defs` → `.claude/agents`, `.codex/agents`, runners, budgets/ledger | dynamic roles reuse every one of these parts |
| Sandbox | `runtime.py`: apple/container / docker / podman argv builders; the SDK image is amd64-only | a second image, **`editz-fx`**, multi-arch and native |
| Gates | `blackcheck.py` (blackdetect + black edges), compose's report, QA agent | the asset validation pipeline (§7) |

## 3. The asset model

### 3.1 Kinds

| Kind | What it is | Payload (Tier 1) | Tier 2? | Consumed by |
|---|---|---|---|---|
| `look` | colour transform + finish | `Look` params → `.cube` + finish params | no | grade |
| `transition` | 2 inputs → 1, `d` frames | xfade `custom` expr **or** a 2-input filter graph | yes | compose join graph |
| `effect` | time-varying per-clip op (may use `t`, beats, clip progress) | 1-input filter graph | yes | compose clip chain |
| `filter` | stateless per-frame image op (a stylise building block) | 1-input filter graph, no time vars | yes | effects, recipes, reel-level `filters` |
| `graphic` | SVG overlay template with keyframes | sanitised SVG + manifest (today's format, v2) | no | graphics |
| `text-style` | ASS style + animation | style fields + whitelisted override-tag keyframes | no | ass |
| `sound` | synthesised SFX patch | synth graph (NumPy interpreter) | no | audio sfx bus |
| `recipe` | multi-step edit pattern | macro over plan primitives + asset refs | no | `editz expand` |
| `format` | whole-reel structure | ordered sections with constraints | no | Director + `check_plan` |
| `role` | specialist agent definition | prompt, tool subset, model, budget, hook, output contract | no | orchestrator, export-defs |

`effect` and `filter` share one graph DSL. A `filter` may not read the time variables (`t`, `n`, `p`, `beat_*`), so it is pure per frame and safe to cache. This difference is checked, not just documented.

### 3.2 Common manifest

Every asset is `manifest.json` plus a payload. The pydantic models are strict, like `edit.py` (`extra="forbid"`, `strict=True`, `allow_inf_nan=False`):

```python
AssetName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")]
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
Kind = Literal["look", "transition", "effect", "filter", "graphic", "text-style", "sound", "recipe", "format", "role"]
AssetRef = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,47}@[0-9]{1,4}(#[0-9a-f]{12,64})?$")]

class ParamSpec(BaseModel):            # one tunable parameter
    model_config = STRICT
    type: Literal["number", "int", "bool", "enum", "colour", "text", "direction"]
    default: float | int | bool | str
    min: float | None = None           # required for number/int
    max: float | None = None
    step: float | None = None
    choices: list[str] = []            # enum
    unit: Literal["", "s", "frames", "beats", "deg", "px@1080", "db", "hz", "share"] = ""
    doc: Annotated[str, Field(max_length=200)] = ""
    animatable: bool = False           # may be keyframed in a plan

class Provenance(BaseModel):
    model_config = STRICT
    origin: Literal["builtin", "agent", "user", "imported", "migrated"]
    agent: str | None = None           # "director", "colorist", "x-motion-designer", ...
    runner: str | None = None          # sdk | claude-code | codex | interactive
    model: str | None = None
    project: str | None = None
    run: str | None = None             # runs/<ts>
    prompt_sha256: str | None = None   # hash of the instruction text + task; the text itself stays in the run folder
    request: Annotated[str, Field(max_length=500)] = ""   # the asset request that led to it
    parent: AssetRef | None = None     # the asset it was derived from
    imported_from: str | None = None   # pack sha256

class Manifest(BaseModel):
    model_config = STRICT
    schema_version: Literal[1]
    kind: Kind
    name: AssetName
    version: Annotated[int, Field(ge=1, le=9999)]
    tier: Literal[1, 2]
    engine: Literal["builtin", "xfade-expr", "graph", "look", "svg", "ass", "synth", "macro", "format", "role", "python"]
    title: Annotated[str, Field(max_length=80)]
    description: Annotated[str, Field(max_length=600)]
    tags: Annotated[list[Tag], Field(max_length=16)] = []
    moods: Annotated[list[Tag], Field(max_length=8)] = []     # calm, energetic, cinematic, playful, gritty, ...
    params: Annotated[dict[ParamName, ParamSpec], Field(max_length=24)] = {}
    requires: Annotated[list[AssetRef], Field(max_length=32)] = []   # pinned deps (always with #hash once saved)
    constraints: Constraints = Constraints()   # per kind: frames range, same_source, needs_beats, aspect-agnostic, ...
    cost: CostEstimate                 # §6.4
    content_sha256: str                # over the canonical payload (§3.4)
    created: datetime
    provenance: Provenance
```

`validation.json` (written by the gate, §7) and the review state (§3.5) are kept **outside** the manifest, so a manifest never changes after it is published.

### 3.3 On-disk layout

```
$EDITZ_LIBRARY  (default: [paths] library_dir, else ${XDG_DATA_HOME:-~/.local/share}/editz/library — same rule on macOS and Linux)
  .lock                              # flock: one publisher at a time (library.py's pattern)
  index.sqlite                       # search cache; rebuilt from the manifests whenever it is missing or stale
  reviews.jsonl                      # append-only review log (source of truth for status)
  attempts.jsonl                     # failed attempts: kind, name, run, gate, reason (never offered)
  objects/<kind>/<name>/<version>-<hash12>/
      manifest.json                  # immutable
      payload/                       # kind-specific: expr.json | graph.json | look.json + look.cube |
                                     #   template.svg + template.json | style.json | patch.json | macro.json |
                                     #   format.json | role.json + prompt.md | processor.py (tier 2)
      previews/still.png  clip.mp4  sheet.png  [audio.wav waveform.png]
      validation.json                # gate results, timings, editz version, ffmpeg version
  refs/<kind>/<name>.json            # {"latest": 3, "versions": {"1": "<hash12>", ...}} (rewritten under .lock)
  review/index.html                  # generated (§12.2)

projects/<p>/library/                # per-project overlay, same layout (optional)
  objects/...                        # project-only assets (e.g. made with --invent-scope project)
  pins.json                          # {"glitch-slice": "glitch-slice@2#<hash>"}: the project's chosen versions
  local-reviews.jsonl                # project-scoped reject/favourite (e.g. "never in this project")
```

The library is resolved in this order: project overlay → global library → built-ins (package resources, read only). A project asset may shadow a global name only on purpose (`pins.json`). Built-in names are reserved, which is today's graphics rule extended to every kind.

**Migration.** On first use, `editz library migrate` imports `luts/*.json|cube` as `look` assets (origin `migrated`) and `[paths] graphics_dir` templates as `graphic` assets. The old folders stay readable, and `--look <name>` and the graphics `template` keep resolving through the library, so no existing plan breaks.

### 3.4 Versioning, hashing, references

- **Content hash.** `content_sha256` is SHA-256 over this list: the JCS-canonical JSON of the manifest's semantic fields (kind, name, engine, tier, params, requires, constraints), then each payload file as `path\0len\0bytes`, in sorted path order. Previews and validation are excluded, because they are re-derivable.
- **Versions.** A version is a per-name integer that only grows. Publishing content that differs from `latest` makes `latest+1`. Publishing the same hash returns the existing version, which is idempotent. A near-duplicate check (the LUT distance for looks, the preview SSIM ≥ 0.98 on the reference clip for visual kinds) proposes reuse of the existing asset instead of a new one. This extends today's `find_duplicate`.
- **References.** A reference is `name@version`, optionally followed by `#hash`. Plans may write `glitch-slice@2`. `editz expand` resolves every reference and writes a **lockfile**, `reels/<n>/assets.lock.json`, that maps each reference to its full hash. A re-run with a lockfile renders bit-identically even after newer versions appear. Dependencies inside assets (`requires`) are always stored with the hash.
- **Dependency rules.** Recipes may require transitions, effects, filters, text-styles, sounds and graphics. Formats may require recipes and all of those kinds. Effects may require filters. Cycles are refused. Depth is at most 4. A rejected dependency makes its dependents **unavailable** (they are not deleted), shown as `blocked-by` in `library list`.
- **Deletion and garbage collection.** `rm` tombstones the asset in `reviews.jsonl` and moves the object to `trash/`. `editz library gc [--dry-run]` deletes rejected assets, trashed objects and unused drafts (`runs/*/drafts/`, failed attempts' renders) once they are older than 30 days. It never touches favourites or kept assets, or any hash that a lockfile references (`assets.lock.json` in any project it can see). `--dry-run` lists what would go and why. A lockfile that pins a tombstoned hash keeps rendering from `trash/`, because gc skips it.

### 3.5 Review states

`unreviewed` (validated, not yet reviewed; shown as "new") → `favourite` | `kept` | `rejected` | `deleted`. G10 may add the flag `qa-skipped`. The state is per name@version. `reject --all-versions` rejects the name. The status is replayed from `reviews.jsonl` (`{ts, ref, action, by, note}`), so it can be audited and merged on import. Agents only see `favourite`, `kept` and `unreviewed`, and never `rejected`, `deleted`, `blocked-by` or `unvalidated`.

## 4. Authoring loop

### 4.1 Who authors

- **Inline authoring.** An agent may draft assets of the kinds its role owns. The Colorist owns `look` and `filter` (stylise). All three looks it proposes per reel are saved to the library as `unreviewed` (after the gates), not only the one used. The Director owns `recipe` and `format`. Tools are bound per role (`binding.py`), so the Cameraman never sees `asset_draft`.
- **The Crafter, a new built-in stage.** The Director's plan may hold `asset_requests` (kind, intent, where it is used, constraints). A new built-in agent, **Crafter** (Sonnet by default), fulfils them between Director and checkpoint 1 with the full authoring toolset for transitions, effects, filters, graphics, text styles and sounds. The plan uses placeholders `new:<request-id>` until then. Placeholders are resolved to real refs before checkpoint 1. If the Crafter fails a request, `check_plan` falls back to the request's `fallback_ref` (required, a library or built-in ref), so a failed invention never fails the run.
- **Dynamic roles** (§9) may own any kinds their manifest lists, within the same tools.

### 4.2 MCP tools

All tools are `ToolSpec`s served by both the in-process runner and `editz mcp-serve`, with strict argument models. None of them takes a path; files are named by editz, as in `tools.py` today.

| Tool | Args | Returns |
|---|---|---|
| `library_search` | `kind?`, `tags[]`, `moods[]`, `text?` (FTS over title/description/tags), `favourites_only`, `tier?`, `limit≤30` | ranked rows: ref, title, tags, moods, params summary, status, uses, cost class; thumbnails only on request (image budget) |
| `library_show` | `ref`, `with_preview: bool` | manifest (inside `<untrusted_data>`), params schema, validation summary, contact sheet image |
| `asset_schema` | `kind`, `engine` | JSON schema of the payload + the whitelisted filter/function table with bounds (§6) |
| `asset_draft` | `kind`, `engine`, `name`, `payload`, `params`, `tags`, `moods`, `description` | `draft_id` + static validation errors (no render). Drafts live in `runs/<ts>/drafts/` |
| `asset_preview` | `draft_id \| ref`, `params?`, `on: "reference" \| "reel"`, `what: still\|clip\|sheet\|audio` | rendered images (sheet = 3×3 frames at fixed progress points; clip → sheet + motion strip for the model) + cost measured |
| `asset_validate` | `draft_id` | full gate run (§7): pass/fail per gate with numbers |
| `asset_save` | `draft_id`, `request_id?` | `name@version#hash` (runs the gate if not already passed; refuses if any gate fails or the invention budget is spent) |
| `asset_fork` | `ref`, `name?` | a new draft prefilled from an existing asset (provenance.parent) |
| `recipe_expand_preview` | `ref \| draft_id`, `bind` (clip ids), `params` | the plan diff the recipe would make + a sheet of the affected span |

**Reference media.** `on: "reference"` renders against a fixed, bundled 4 s pair of 1080×1920 test clips (synthetic: a gradient, a sharp edge chart, a moving disc and a face-safe "rider" silhouette; deterministic, no footage needed). `on: "reel"` renders against the current reel's reframed clips at 540×960, so the agent judges the asset on the real shot. Previews saved to the library always use the reference media, so assets can be compared with each other. Reel previews stay in the run folder.

### 4.3 The iteration loop

```
asset_schema → asset_draft ──(static errors?)──► fix
      │
      ▼
asset_preview(sheet) → model looks at frames: does it read as "<intent>"? artefacts? too strong?
      │                                  └─ refine params/payload → asset_draft (same name, new draft_id)
      ▼
asset_validate → asset_save → plan uses name@version
```

The binder enforces these caps (configured in `[library.authoring]`):

```toml
[library.authoring]
max_drafts_per_asset = 6          # draft → preview cycles per asset before it must save or give up
max_previews_per_call = 12        # preview renders per agent call (each sheet is 1 image of the image budget)
max_preview_seconds = 4.0
preview_size = "540x960"
max_render_s_per_preview = 20     # wall clock; slower = cost gate fails early
```

Each preview image counts against the call's `ImageBudget`. Each authoring call is an ordinary `AgentCall`, so `max_usd`, `max_tokens`, `max_turns`, `timeout_s`, the run caps and the usage ledger all apply unchanged. Prompts get a short "authoring guide" section per kind (`prompts/authoring/<kind>.md`): the DSL, three worked examples, and the rule "prefer a library asset; fork before you invent".

## 5. Discovery and selection

### 5.1 Ranking

`library_search` ranks with a deterministic score:

```
score = 3·favourite + 1·kept + 2·jaccard(tags ∪ moods, query/brief terms) + 0.5·log1p(uses_kept_reels)
        + 0.5·validation_quality − 1·cost_class − 0.5·[new and not yet used in a kept reel]
```

`rejected`, `deleted`, `blocked-by` and assets whose tier is unavailable on this machine are filtered out in SQL. They are never just ranked low. A Tier 2 asset is unavailable when the `editz-fx` image or the runtime is missing. `uses_kept_reels` counts exports the owner approved at checkpoint 2.

### 5.2 Library digest in prompts

Every agent that can use assets gets a **library digest** in its task. The digest lists the top K per relevant kind (default K=8), ranked against the brief and Scout's tags, each as one line: `ref · title · tags · params`. It sits inside `<untrusted_data>`, because titles and descriptions are agent-authored. The agent asks for more with `library_search`.

### 5.3 Invention versus reuse

- **Invention budget per run:**

  ```toml
  [library]
  invent = "low"               # off | low | normal | bold   (editz run --invent ..., overrides); default low: reuse first
  [library.budget]             # per run; "normal" values shown; low = 1/1/0, bold = 6/3/1
  max_new_assets = 3
  max_new_per_kind = 2
  max_new_roles = 0            # roles also need [roles] enabled (§9)
  max_usd_share = 0.35         # share of max_usd_per_run that authoring calls may spend
  ```

- **The brief steers the budget.** The Director's output has `invention: {level, why}`. A brief that asks for something "new / signature / experimental" may raise the level by one step, but never above `[library] invent_max` (default `bold`). A brief that names library assets, or asks for consistency with earlier reels, lowers it to `low`. The Director must justify every `asset_request` against the digest ("no existing transition does a vertical light-leak wipe"). `check_plan` rejects a request when a library asset with tag overlap ≥ 0.6 exists and the justification doesn't name it.
- **`--auto` runs** use the configured level and no escalation. `--invent off` gives today's behaviour, with library reuse still on. The default is `low` (owner decision): reuse first, and invent only when nothing in the library fits.

## 6. Tier 1: declarative DSL and validation

Agents never write ffmpeg syntax directly. They write JSON that editz validates and then serialises with its own escaping. One module, `editz/fx/`, holds the whitelist, the expression parser, the graph compiler and the cost model, and nothing else builds filter strings from agent data.

### 6.1 Expression language

The language is a strict subset of ffmpeg's `av_expr` grammar. editz parses it into an AST with its own recursive-descent parser, never `eval`, and re-emits it in canonical form.

- **Operators:** `+ - * / ^`, unary `-`, comparisons only through functions, parentheses. Numeric literals are finite, with `|x| ≤ 1e6`. There are no SI suffixes and no strings.
- **Allowed functions:** `abs acos asin atan atan2 between bitand bitor ceil clip cos cosh eq exp floor gauss gcd gt gte hypot if ifnot isinf isnan lerp log lt lte max min mod not pow round sgn sin sinh sqrt squish tan tanh trunc`, plus `st(i,v)`/`ld(i)` with a literal `i` in 0–9, and `random(i)` with a literal `i` (seeded through the slot, so it is deterministic).
- **Denied functions:** `time` (wall clock, so non-deterministic), `print` (log spam), `while`, `root` and `taylor` (unbounded iteration), and any name not on the allowed list.
- **Variables:** per context, from a table:
  - xfade custom: `X Y W H PLANE A B a0..a3(x,y) b0..b3(x,y)`, and editz's own `p` (progress 0→1), which is compiled to ffmpeg's `P` convention. A build-time probe render pins that convention, and a test fails if an ffmpeg release flips it.
  - geq/lut: `X Y W H N T p r g b lum`.
  - filter params: `t n`.
  - Beat variables are compiled to constants or piecewise expressions by editz: `beat_phase`, `beat_period`, `downbeat`, `clip_p`. Agents never read files for beats.
- **Caps:** at most 2,000 characters, 200 AST nodes, depth 24, and 10 `st`/`ld` slots. The `pixel_ops` estimate is the node count weighted by function (trigonometric and `pow` = 4, `aN/bN` sampling = 6).

### 6.2 Filter graph DSL

```json
{"engine": "graph", "inputs": 1, "frames": "same",
 "nodes": [
   {"id": "s", "filter": "split", "params": {"outputs": 2}, "in": ["in0"]},
   {"id": "b", "filter": "gblur", "params": {"sigma": {"param": "glow_px", "scale": "width"}}, "in": ["s:1"]},
   {"id": "m", "filter": "blend", "params": {"all_mode": "screen", "all_opacity": {"param": "strength"}},
    "in": ["s:0", "b"]}
 ],
 "out": "m"}
```

- Values are typed: a literal, `{"param": name, "scale"?: "width"|"height"|"fps"|"beat"}`, or `{"expr": "..."}` where the filter option is declared expression-capable.
- Labels are generated by editz (`fx<k>_<id>`), so agent ids never reach the graph text. Strings exist only as enum choices from the whitelist table.
- **Structural rules:**
  - The graph is acyclic and every node is reachable.
  - Fan-out and fan-in happen only through `split`/`blend`/`overlay`.
  - There are at most 24 nodes and at most 4 `split` outputs.
  - **Frame invariance:** for effects and filters, N frames in give N frames out. Transitions take two inputs of `d` frames each and give `d` frames. Filters that change timing (`setpts`, `trim`, `select`, `framerate`, `minterpolate`, `fps`, `loop`) are not on the whitelist. Speed changes stay a plan primitive.

**Whitelist v1** (bounds are per parameter; `E` = expression allowed):

| Filter | Params and bounds | Cost class |
|---|---|---|
| `eq` | brightness −0.5..0.5 E, contrast 0.5..2 E, saturation 0..3 E, gamma 0.5..2 E, `eval=frame` set by editz | 1 |
| `colorbalance`, `colorchannelmixer`, `huesaturation`, `colortemperature`, `exposure`, `hue` (h E, s E) | each channel −1..1 / temperature 2000..12000 / exposure −2..2 | 1 |
| `curves` | ≤ 8 points per channel, increasing x, 0..1 | 1 |
| `lutrgb`, `lutyuv` | per-channel E (single-pixel context: `val`, `clipval`, `maxval`) | 1 |
| `gblur` | sigma 0.1..0.05·W, steps 1..4 | 2 |
| `boxblur`, `unsharp` | radius ≤ 0.03·W, amount −2..2 | 2 |
| `noise` | strength 0..40, flags t+u, **seed injected by editz** (`effects.seed_for`) | 1 |
| `vignette` | angle 0..π/2 E, `eval=frame` | 1 |
| `chromashift`, `rgbashift` | shifts ≤ 0.02·W px | 1 |
| `lagfun` | decay 0.5..0.99 | 2 |
| `tmix` | frames 2..8, weights ≤ 8 numbers | 3 (temporal: allowed for effects only) |
| `edgedetect`, `negate`, `hflip`, `vflip`, `transpose` (square crops only) | enums | 1 |
| `rotate` | angle E within ±π, fillcolor from palette, `ow/oh` fixed by editz | 2 |
| `crop` + `scale` (paired, back to input size) | crop w/h E ≥ 0.25·input, scale flags enum | 2 |
| `split`, `blend` (`all_mode` enum, `all_opacity` 0..1, `all_expr` E), `overlay` (internal inputs only, x/y E) | — | 1–3 |
| `geq` | lum/cb/cr/r/g/b E, ≤ 120 AST nodes | **4** (per-pixel interpreter) |
| `xfade` | `transition` enum of ffmpeg's built-ins, or `custom` + `expr` E | 1 built-in, 4 custom |
| `drawbox` | E geometry, palette colours, no text | 1 |

**Never allowed** (documented so reviewers can grep; the whitelist is the real rule):

- filters that read or write files or the network: `movie`, `amovie`, `sendcmd`/`asendcmd` (file and inline), `zmq`/`azmq`, `ladspa`, `lv2`, `frei0r`, `lut3d`/`haldclut`/`lut1d` with a file (looks go through the `look` kind and editz's own `.cube`), `subtitles`/`ass` (editz owns text), `drawtext` (`textfile`/`fontfile`), `ocr`, `dnn_*`, `vmaf`/`libvmaf` model paths, `signature`, `metadata` with `file`
- every lavfi **source** (`*src`, `color`, `nullsrc`, `testsrc`, ...), so a graph only transforms its inputs
- `select`, `streamselect`, `concat`, `trim`, `setpts`, anything that changes timing, and any `filename`/`file`/`script`/`model` option on any filter

### 6.3 Per-kind Tier 1 engines

- **`transition`:** engine `xfade-expr` (an expression over `A`, `B`, `p`, coordinates), or `graph` with two inputs, `in0` = outgoing tail and `in1` = incoming head, each `d` frames, after today's `tpad` scheme. The whip stays native: an asset may *extend* it (`base: "whip"`, adding a graph over the swept frames, e.g. a light streak), but it can't change reframe's sweep.
- **`effect` / `filter`:** engine `graph`, slotted into `effects.chain` at `[r<i>] → [c<i>]` before the look. Built-in effects are re-expressed as seeded library assets (`vignette-pulse@1`, ...). Golden tests make sure the output is the same as today's filter strings.
- **`look`:** today's `Look` model and bake. An agent may also give a **LUT recipe**: `curves`, `eq`, `colorbalance`, `huesaturation` and `lutrgb` nodes only, run through the HALD bake. The `.cube` is always editz-generated and never agent text.
- **`graphic`:** today's template format v2. The `{{expr}}` language is unchanged, `keyframes` per param are allowed in the manifest (`animatable` params), and `svgsafe.sanitize` runs on the raw template and on every filled frame, as today. The element and attribute whitelists are unchanged. SMIL (`animate*`) stays forbidden, so animation is only editz keyframes.
- **`text-style`:** `CueStyle` fields plus an `animation` program: ≤ 12 keyframes of a whitelisted ASS override-tag set (`\fscx \fscy \frz \fry \frx \alpha \1a..\4a \blur \bord \shad \fsp \clip(rect) \move \org`), with numeric bounds and time in ms relative to the word or line. editz emits `\t(...)`. Free ASS text is never accepted, and `\p` drawing mode, `\fn` (fonts come from the reel's pair) and `\r` are never allowed.

### 6.4 Cost model and caps

```python
class CostEstimate(BaseModel):
    model_config = STRICT
    cost_class: Literal[1, 2, 3, 4]
    est_ms_per_frame_1080: float        # static estimate (per-filter coefficients × pixels × expr weight)
    measured_ms_per_frame_1080: float | None = None   # from the validation render, scaled from 540p
    temporal_frames: int = 1            # tmix/lagfun look-back
```

- The static estimate is Σ filter coefficient × (W·H) × expression weight. Coefficients are calibrated once per machine by `editz library calibrate` (it renders each whitelisted filter on the reference clip) and cached. Built-in defaults are used before that.
- **Caps** (per 1080×1920 frame), with `[library.cost]` overriding:
  - transition: 120 ms (it only covers ≤ 30 frames)
  - effect/filter: 40 ms
  - whole-reel `filters`: 25 ms
  - a reel's total extra cost: ≤ 2× the reel duration in wall time on the calibrated machine
- The gate fails a draft when *either* the estimate or the measurement exceeds its cap. `asset_preview` reports both, so the agent can trade quality for speed. The Director's `check_plan` sums the costs of the assets a plan uses and rejects plans over the reel budget.

## 7. Validation gates

Every gate runs in `asset_validate`, on the reference media and at the default, minimum and maximum of each numeric param (3 renders, or 3^k capped at 9 combinations by a seeded Latin hypercube). Results go to `validation.json`. **Only an asset that passes every gate is published.** A failure appends to `attempts.jsonl` and returns the numbers to the agent.

| Gate | Check | Applies to |
|---|---|---|
| G0 static | schema; whitelist; expression caps; SVG sanitiser; AST denylist (Tier 2); dependency refs resolve to offered assets; name not reserved | all |
| G1 renders | ffmpeg (or the sandbox) exits 0 within `max_render_s`; output decodes | visual, sound |
| G2 frames | frame count is exactly the input's (effects/filters) or `d` (transitions); size, pix_fmt and timebase unchanged | visual |
| G3 black | `blackcheck.check_video` (blackdetect + black edges) on the output finds nothing that wasn't in the input | visual |
| G4 numeric sanity | no NaN/Inf (Tier 2 float intermediates; expression outputs probed by `signalstats`); no frame fully clipped (≥ 98% pixels at 0 or 255 when the input had < 50%) | visual |
| G5 flicker | per-frame mean luma delta: no spike > max(12, 4× the input's p95 delta) outside a transition's declared flash window; temporal SSIM jump bounded | visual |
| G6 identity/endpoints | transition: frame 0 ≈ A and frame d−1 ≈ B (PSNR ≥ 30 dB at the ends; only `flash`-tagged assets may waive this); an effect with `identity_at` params ≈ input | transition, effect |
| G7 determinism | two renders of the same inputs + params give bit-identical output hashes (video) / sample-identical (audio) | all rendered |
| G8 A/V | sound: exact sample count for the declared duration at 48 kHz, true peak ≤ −1 dBTP pre-mix, no DC offset > 0.01; recipes: expanded plan keeps the reel's frame count and cut times (`check_plan`) | sound, recipe, format |
| G9 cost | §6.4 caps | all rendered |
| G10 visual QA | a QA-agent call (`asset_review` kind, Haiku-class, ≤ 4 images, ≤ $0.05) on the contact sheet: "does this match its description; is it broken, offensive, or a near-copy of `<k nearest assets>`?" → pass / fail + one line. One cheap model call on still frames per asset, counted against the run budget. Skipped when the budget is spent; the asset is then published as `unreviewed` with the flag `qa-skipped`, which ranks it below other unreviewed assets | visual |

Recipes and formats are validated by expanding them against the reference reel fixture (12 synthetic clips + a 120 BPM grid) and running `check_plan` and a 540p compose of the affected span through G1–G5. Roles are validated statically (§9.4).

## 8. Plan schema changes

All changes are additive and optional. `version` stays 1, as in Plan 5, and an older editz refuses the new keys (`extra="forbid"`).

```python
class AssetUse(BaseModel):
    model_config = STRICT
    ref: AssetRef | NewRef                       # "glitch-slice@2" or "new:r1" (resolved before checkpoint 1)
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=24)] = {}
    keyframes: Annotated[list[ParamKeyframe], Field(max_length=20)] = []   # animatable params only

class Transition(BaseModel):                     # existing model, one new type
    type: Literal["cut", "dissolve", "slide", "zoom", "blur", "whip", "asset"] = "cut"
    asset: AssetUse | None = None                # required iff type == "asset"
    ...                                          # frames / beats / direction unchanged

class Effects(BaseModel):                        # existing fields stay; new stack applied after them, in order
    ...
    stack: Annotated[list[AssetUse], Field(max_length=4)] = []

class SfxCue(BaseModel):
    model_config = STRICT
    sound: AssetUse
    at: ReelSeconds | AnchorRef                  # "cut:c04" | "beat:16" | "downbeat:4" | "drop:1" | "cue:hook"
    align: Literal["start", "peak", "end"] = "peak"   # which point of the sound lands on `at`
    gain_db: Annotated[float, Field(ge=-30, le=6)] = 0.0
    pan: Annotated[float, Field(ge=-1, le=1)] = 0.0

class RecipeUse(BaseModel):
    model_config = STRICT
    recipe: AssetUse
    bind: Annotated[dict[SlotName, ClipId], Field(max_length=8)]   # recipe slot → plan clip
    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,24}$")]

class ReelPlan(BaseModel):                       # new optional fields
    ...
    format: AssetUse | None = None               # reel structure the Director followed
    sections: Annotated[list[SectionMark], Field(max_length=12)] = []   # clip id ranges per format section
    recipes: Annotated[list[RecipeUse], Field(max_length=12)] = []
    filters: Annotated[list[AssetUse], Field(max_length=3)] = []        # whole-reel, after the look
    sfx: Annotated[list[SfxCue], Field(max_length=60)] = []
    asset_requests: Annotated[list[AssetRequest], Field(max_length=8)] = []   # Director → Crafter; empty after craft
    invention: Invention | None = None
```

`CueStyle.animation` and `Graphic.template` also accept an `AssetRef` (a `text-style` or `graphic`), so built-in names keep working unchanged.

### 8.1 Deterministic expansion

`editz expand <p> --reel n` (also run by compose, and by the orchestrator before checkpoint 1) is a **pure function** of the plan, the lockfile, the beat grid and the probe. It works in four steps:

1. Resolve every ref to `name@version#hash`, then write or verify `assets.lock.json`.
2. Expand `recipes` in plan order. A recipe's macro is a list of **ops** on its bound clips, from a closed set:
   - `set_speed {slot, segments}`
   - `set_transition {into_slot, use}`
   - `add_effect {slot, use}`
   - `trim {slot, in_delta_beats, out_delta_beats}`
   - `add_cue {role, text_param, at}`
   - `add_graphic {use, at, dur}`
   - `add_sfx {use, at, align}`
   - `duck {from, to, gain_db}`
   - `set_camera_hint {slot, push_in | hold}`

   Op parameters are expressions (§6.1, numbers only) over the recipe's params and `beat_period`, `clip_len_s[slot]` and `fps`. At most one recipe may set a given clip field (e.g. `speed` of clip c03); two recipes may target different fields of the same clip. A second recipe on the same field is an error, never a silent override.
3. Check the format: section order, per-section duration share ±10%, required roles (hook in section 1, CTA in the last), clip counts, and the transition and recipe palette per section.
4. Write `reels/<n>/plan.expanded.json`, a plain v0.5-style `ReelPlan` with only today's primitives plus resolved `AssetUse`, and `expansion.json` (which op came from which recipe). Compose, QA and checkpoints read the expanded plan. The authored plan stays the source the Director edits.

**Example recipe** (`speed-ramp-reveal@1`, `payload/macro.json`):

```json
{"slots": ["a"], "params": {"ramp_beats": 1.0, "slow": 0.4},
 "ops": [
   {"op": "set_speed", "slot": "a", "segments": [
     {"from": "in", "to": "in + ramp_beats*beat_period", "speed": "slow"},
     {"from": "in + ramp_beats*beat_period", "to": "out", "speed": "1.6"}]},
   {"op": "add_effect", "slot": "a", "use": {"ref": "flash@1"}, "at": "in + ramp_beats*beat_period"},
   {"op": "add_sfx", "use": {"ref": "riser-soft@1", "params": {"len_beats": "ramp_beats"}},
    "at": "clip_start(a) + ramp_beats*beat_period", "align": "end"}]}
```

**Example format** (`hook-build-peak-outro@1`, `payload/format.json`):

```json
{"sections": [
   {"name": "hook",  "share": 0.12, "clips": [1, 2], "require": ["cue:hook"], "transitions": ["cut", "whip"]},
   {"name": "build", "share": 0.38, "clips": [3, 6], "recipes_any": ["speed-ramp-reveal"]},
   {"name": "peak",  "share": 0.35, "clips": [3, 8], "on_drop": true, "transitions_any": ["whip", "asset"]},
   {"name": "outro", "share": 0.15, "clips": [1, 2], "require": ["cue:cta"], "music_end": "phrase"}],
 "fits": {"min_s": 15, "max_s": 60, "moods": ["energetic", "adventurous"]}}
```

The Director picks a format from the digest, or invents one through an `asset_request` of kind `format`. It authors those itself, since formats belong to it. `check_plan` reports format violations like any other plan problem, before submission.

## 9. Dynamic roles

### 9.1 Role manifest (`payload/role.json` + `payload/prompt.md`)

```python
class RoleSpec(BaseModel):
    model_config = STRICT
    slug: AssetName                                  # agent id becomes "x-<slug>" (prefix reserved for dynamic roles)
    title: Annotated[str, Field(max_length=40)]      # "Motion Designer"
    what: Annotated[str, Field(max_length=160)]      # one line, used in .claude/.codex descriptions
    hook: Literal["after-director", "after-cameraman", "after-colorist-look", "before-qa"]
    inputs: Annotated[list[Literal["plan", "beats", "reel-stills", "draft-sheet", "scout", "library-digest",
                                   "brief"]], Field(max_length=6)]
    tools: Annotated[list[ToolName], Field(max_length=12)]   # subset of ROLE_TOOLS (below)
    output: Literal["plan-patch", "asset-requests", "sfx-cues", "notes"]   # fixed contracts; no custom schemas
    owns_kinds: Annotated[list[Kind], Field(max_length=4)] = []   # kinds it may author (never "role")
    model: Literal["haiku", "sonnet", "opus"] = "sonnet"     # mapped through [agents] model ids per runner
    budget: RoleBudget                                # max_usd ≤ 1.0, max_turns ≤ 12, max_images ≤ 24, timeout ≤ 600 s
```

- `ROLE_TOOLS` is the dynamic-role whitelist: `library_search library_show asset_schema asset_draft asset_preview asset_validate asset_save beats stitched_view look_preview text_preview check_plan` and the output's own `submit_result`. `role_draft` is never on it, so roles cannot create roles. The Tier 2 tools are only allowed when `[roles] allow_tier2 = true`.
- The `plan-patch` output is a list of the same closed ops as recipes (§8.1), applied to the expanded plan and re-checked by `check_plan`. A role can add effects, sfx, graphics, cues and recipe uses. It can't remove clips, change sources or touch camera paths.
- The prompt is at most 6 KB of Markdown. editz always prepends `_common.md` and the untrusted-data rules, and appends the output contract. A role prompt cannot replace them.

### 9.2 Creating and scheduling

- **Creating.** Only the Director (built-in) has `role_draft`, used when `max_new_roles ≥ 1` and `[roles] enabled = true` (default false until v0.11.0 ships, then true with `max_new_roles = 0` under `invent = normal` and `1` under `bold`). The Director may also *select* existing roles from the digest (`plan.roles: [ref]`, at most 3 per run).
- **Scheduling.** The orchestrator's stage graph gets fixed **hook points**. A dynamic role becomes a stage `x-<slug>` at its hook, run once per reel, with at most 1 QA send-back (`redo_limit` applies). Stages are ordered by hook, then by role name. Two roles on the same hook run one after the other, never in parallel, so their patches apply deterministically. `--from x-<slug>` works like any stage.
- **Budget.** Each role call is an `AgentCall` against the run caps. Roles together may spend at most `[roles] max_usd_share` (default 0.25) of the run. A role whose call fails or is rejected twice is skipped, its patch is dropped and the failure is logged. A dynamic role never fails the run.

### 9.3 Export to Claude Code and Codex

`defs.py` currently iterates over the fixed `AGENTS` tuple. The change is that `AGENTS` becomes `BUILTIN_AGENTS + library_roles(status in {favourite, kept, unreviewed})`:

- `.claude/agents/editz-x-<slug>.md`: front matter `tools: mcp__editz_x-<slug>__*` (exactly its tools), and a `model` alias. The body is the same `workflow()` + `instructions()`, with the role prompt in place of a built-in prompt.
- `.codex/agents/editz-x-<slug>.toml`, and `.mcp.json` gets server `editz_x-<slug>` (`editz mcp-serve --agent x-<slug>`).
- `editz agents export-defs` writes them, and `--check` treats a library change as drift. A role created during an interactive run is exported at once into the workspace. If Claude Code doesn't load the new subagent file mid-session, the run falls back to running that role through the claude-code runner as a subprocess (headless `claude -p` with the generated definition, its MCP server and budget), exactly as the `claude-code` runner runs built-in agents today. The interactive session just waits for that stage.
- Rejected roles are removed from the generated files on the next `export-defs`.

### 9.4 Safety limits

At most 3 dynamic roles run per run and at most 20 roles are offered in the library digest. The static validation (G0) for roles checks:

- the prompt is within its size cap
- no tool outside `ROLE_TOOLS`
- no `owns_kinds: role`
- the prompt contains no zero-width or bidi controls
- it has no URL or shell-looking lines (a heuristic; it only warns)
- the budget is within the caps

A dry-run against the reference reel fixture with the `FakeRunner` checks that the output contract binds. The first live use of an `unreviewed` role is flagged on the checkpoint page.

## 10. Sound design

### 10.1 Synthesis (kind `sound`, engine `synth`, Tier 1, in-process NumPy)

A patch is a small DAG that editz's own interpreter evaluates (`editz/sfx.py`, NumPy only, so it works in the binary). Agent-written expressions are never evaluated in Python. All synthesis is at 48 kHz, float64, mono or stereo.

| Node | Params (bounds) |
|---|---|
| `osc` | wave sine/saw/square/tri, freq 20..12000 Hz, `freq_env` |
| `noise` | white/pink/brown, **seeded from the asset hash + cue index** |
| `env` | adsr (each 0..4 s) or exp decay (τ 0.005..2 s), curve −8..8 |
| `sweep` | linear/exp frequency or cutoff ramp from→to over a duration |
| `biquad` | lp/hp/bp/notch, cutoff 20..20000 (or a `sweep`), Q 0.3..20 |
| `gain` / `mix` / `pan` | gain −60..+12 dB, ≤ 8 inputs |
| `shape` | tanh drive 0..10, bitcrush bits 4..16 |
| `delay` / `reverb` | delay 1..500 ms, feedback ≤ 0.8; reverb = fixed Schroeder (room 0..1, damp 0..1) |
| `reverse`, `fade` | — |

The seeded library includes `whoosh-air`, `whoosh-low`, `riser-soft`, `riser-tension`, `impact-sub`, `hit-snap`, `glitch-tick` and `swell`. Duration is a param in seconds or beats, so the length always matches the transition or ramp exactly. The patch output is cached as `cache/sfx/<hash>-<params hash>.wav`. aevalsrc is not used: the NumPy interpreter is deterministic, easy to test, and keeps arbitrary expressions out of the audio path.

### 10.2 Placement, mixing, ducking, loudness

- **Auto-sfx** (`[sfx] auto = "subtle" | "off" | "bold"`): after expansion, every non-cut transition gets a whoosh whose peak lands on the cut, every speed-ramp end gets a riser ending on it, and every `flash` or drop gets an impact. The Director or a Sound Designer role may replace any of these explicitly (`plan.sfx`). Explicit cues always win, and auto cues are written into `plan.expanded.json` so a re-run repeats them.
- **Bus.** The sfx bus is cue WAVs placed sample-accurately at reel time → per-cue `gain_db`/pan → bus `alimiter` at −6 dBFS. The music bed is **sidechain-ducked** under the bus by `sidechaincompress` (threshold and ratio from config; music cues' `duck` ranges still apply), mixed, and then passed through today's `audio._master`: two-pass loudnorm to `loudness_lufs` (−14), the 4× oversampled limiter to `true_peak_db` (−1 dBTP) and the AAC retry loop. This keeps loudness compliance in one place.
- **Checks.** compose.json reports bus short-term loudness. QA gets an automatic issue if an sfx peak is louder than the music by > 6 LU short-term or if two sfx overlap > 50% (mud). Export's existing loudness and true-peak checks are unchanged, and `_silent` exports keep the sfx bus; only the music bed is removed, so in-app trending audio still gets the whooshes. `audio_cue.txt` lists the sfx bus.

## 11. Tier 2: sandboxed Python processors

### 11.1 When

Tier 2 is used only when the agent states why Tier 1 can't express the idea. Typical cases are optical-flow-based smears, pixel sorting, datamosh-style effects, particle systems and content-aware masks. `asset_draft` with `engine: "python"` requires `tier2_reason` (≤ 300 chars), and the G10 QA prompt sees that reason. Tier 2 counts double against `max_new_assets`.

### 11.2 Image and command

A separate image, **`editz-fx:<n>`**, is used. It is built from `container/fx/Containerfile`, which ships as a package resource, by `editz build-image --fx`. It is multi-arch and native (linux/arm64 on Apple silicon and arm64 Linux, linux/amd64 on x86_64), so there's no Rosetta and no MediaSDK. Base: `python:3.12-slim`, pinned by digest. The image provides, with wheels pinned by hash: `numpy`, `opencv-python-headless` and editz's small `fxhost` harness. (SciPy, Pillow and scikit-image were dropped to keep it minimal; Decision 14.) It contains no compilers, no pip at runtime, and no network tools.

```bash
# apple/container (macOS)
container run --rm --name editz-fx-3f9a1c2e --network none --cpus 2 --memory 2g \
  --mount type=bind,source=<job>/in,target=/in,readonly \
  --mount type=bind,source=<job>/code,target=/code,readonly \
  --mount type=bind,source=<job>/out,target=/out \
  editz-fx:1 fxhost run --job /in/job.json
# docker / podman (Linux, or Docker on macOS): same argv shape plus hardening flags they support
docker run --rm --name editz-fx-3f9a1c2e --network none --cpus 2 --memory 2g --pids-limit 128 \
  --read-only --tmpfs /tmp:size=256m --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 \
  --mount type=bind,source=<job>/in,target=/in,readonly ... editz-fx:1 fxhost run --job /in/job.json
```

- `runtime.build_run_cmd` grows a `FxProfile` (network none, read-only root where supported, user, pids, tmpfs). `editz doctor` verifies each flag on the selected runtime by running `fxhost selftest`, which tries to open a socket, write outside `/out` and fork, and expects all three to fail. **If the runtime can't enforce `--network none`, Tier 2 is disabled** with a doctor message. **Verified on 2026-10-31** (apple/container 1.5.0, Docker 29 under Colima; table in [`docs/tier2-sandbox.md`](../../tier2-sandbox.md)). apple/container enforces `--network none` (only `lo`), `--read-only`, `--user 65534:65534`, `--cap-drop ALL`, cgroup `--cpus`/`--memory` and read-only bind mounts. It has no `--pids-limit`, so `--ulimit nproc` is used, and each container is its own VM. It has no no-new-privileges flag either: the image has no setuid binaries and an empty capability bounding set. **Tier 2 on macOS therefore doesn't need Docker/Colima.** The same selftest gates both runtimes.
- The host enforces limits: a wall-clock timeout per job (`[fx] timeout_s`, default 120 s for previews and 900 s for a reel), a kill by `--name` (same pattern as `runtime.container_name`, for apple/container's signal bug), and output size ≤ 2× input. `[fx] cpus = 2` and `memory = "2g"`, separate from `[sdk]`.
- **Footage never enters the container directly.** The host decodes the needed frames with ffmpeg into the job folder, so the container sees only `/in`, the processor's code and an empty `/out`.

### 11.3 I/O contract

```
/in/job.json      {"api": 1, "kind": "effect"|"filter"|"transition", "fps": "25/1", "size": [540, 960],
                   "frames": 100, "chunks": ["f0000.npy", ...], "b_chunks": [...],   # transitions: second input
                   "params": {...validated against the manifest...}, "seed": 1234567,
                   "beats": [0.48, 0.96, ...], "clip_start_s": 3.2}
/in/f0000.npy     uint8 [N≤48, H, W, 3] RGB, C-contiguous (np.save, allow_pickle=False on load)
/code/processor.py
/out/f0000.npy    same shape/dtype per chunk;  /out/result.json {"ok": true, "ms_per_frame": 31.2}
```

```python
# processor.py: the only API
API = 1
def process(frames: np.ndarray, ctx: Ctx) -> np.ndarray: ...          # effect / filter, per chunk
def transition(a: np.ndarray, b: np.ndarray, ctx: Ctx) -> np.ndarray: ...   # p = ctx.progress (per frame array)
# Ctx: params (dict), rng (np.random.Generator seeded per chunk from job seed + chunk index), fps, t (per-frame
# seconds), progress, beat_phase (per frame), size, state (dict carried between chunks, ≤ 64 MB, numpy/py scalars)
```

Chunks are processed in order inside one container. `fxhost` loads arrays with `allow_pickle=False` and checks every returned array (shape, dtype `uint8`, finite before the cast, frame count). The host re-encodes the output with ffmpeg. Previews use 540×960. Reel renders run at the output size, chunked, with a per-reel render cache keyed by (asset hash, params, input clip stamp).

### 11.4 Static checks, determinism, failures

- **AST check** (on the host, before anything runs, using `ast` from the stdlib, so it works in the binary):
  - Imports: an allowlist of `numpy`, `math`, `cv2`, `functools` and `itertools` (exactly what the image has; Decision 14).
  - Names that are denied: `open exec eval compile __import__ globals locals vars getattr setattr delattr input breakpoint help memoryview`.
  - No attribute access to a dunder (`x.__class__`) and no string literal that names a dunder.
  - No `np.load`/`np.save`/`np.fromfile`/`tofile`/`memmap`, `cv2.imread`/`imwrite`/`VideoCapture`/`dnn`, `ctypes`, `os`, `sys`, `subprocess`, `socket` or `pickle`, because none of these are importable.
  - At most 400 lines and 32 KB.
- **Runtime layer** (defence in depth; the container is the boundary): `fxhost` runs the processor with a restricted `__builtins__`, a `sys.addaudithook` that raises on `open` outside `/in`/`/out`/`/tmp`, `socket.*`, `subprocess.*`, `os.system`, `ctypes.*` and `import` of non-allowlisted modules, and `RLIMIT_AS`/`RLIMIT_CPU`/`RLIMIT_NOFILE`. It sets `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1` and `cv2.setNumThreads(1)` for bit-exact determinism.
- **Determinism (G7)** runs every preview twice and compares the hashes. A processor that differs is rejected as `nondeterministic`.
- **Failures** are reported as a structured result: `{gate, error_class (timeout | oom | exception | contract | ast | nondeterministic), message (≤ 600 chars, scrubbed of host paths like runner.scrub), traceback_tail (≤ 20 lines, inside the container's paths only)}`. The agent gets this as a tool error, and it is written to `attempts.jsonl`.
- **Unavailable runtime.** Without an `editz-fx` image, Tier 2 assets are `unavailable` (not offered), and a plan that names one fails `check_plan` with "Tier 2 asset X needs `editz build-image --fx`". The run never falls through to running the code on the host.

## 12. Review UX

### 12.1 CLI

```bash
editz library list [--kind transition] [--status new|favourite|kept|rejected|all] [--tag glitch] [--mood calm]
                   [--project trip] [--since 2026-10-20] [--json]
editz library show glitch-slice@2            # manifest, params, provenance, validation, deps, used-by
editz library preview glitch-slice@2 [--params strength=0.8] [--on clip.mp4] [-o out.mp4]   # re-render locally
editz library fav glitch-slice@2             # also: keep, reject [--all-versions] [--note "..."], rm, restore
editz library diff glitch-slice@1 glitch-slice@2
editz library export --kind transition --status favourite,kept -o my-transitions.editzpack
editz library import pack.editzpack [--dry-run]
editz library review [--open]                # writes library/review/index.html
editz library migrate | gc | calibrate | reindex
editz run trip --invent bold                 # off | low | normal | bold
editz checkpoint trip --reject-asset glitch-slice@2   # at a checkpoint: reject + re-plan without it
```

### 12.2 Review page

`library/review/index.html` is a static page that works offline and loads no external resources, like today's checkpoint pages:

- a grid per kind with filters (kind, status, tag, mood, project, run, tier)
- for each asset: the still, a looping `clip.mp4`, the contact sheet, a waveform and audio for sounds, params with defaults and ranges, provenance (agent, model, run, the request text), and the validation numbers
- used-by: reels and lockfiles that pin the asset
- a copy-to-clipboard command per action (`editz library fav …`). The page can't write, so it never needs a server

Agent-authored text is HTML-escaped. SVG previews are shown only as the rendered PNG and never inlined.

### 12.3 Checkpoint integration

The checkpoint 1 and checkpoint 2 pages get a **"New this run"** panel listing the assets created (with previews), where they're used in the reel, and the cost of authoring them. In `--auto` mode they stay `unreviewed`. At a checkpoint, `--reject-asset <ref>` rejects the asset and sends the stage that used it back (Director for recipes and formats, Crafter for the others, Colorist for looks). The fallback ref keeps the plan valid. `editz agents pending --json` includes the list, so the `/editz-reel` skill shows it to the user.

## 13. Security model

All agent-authored content is **untrusted data**: names, titles, descriptions, tags, params, expressions, graphs, SVG, styles, patches, macros, formats, role prompts and Python.

1. **No raw syntax crosses a boundary.** Filtergraphs, ASS and SVG fills are built by editz from validated structures with editz-generated labels and escaping. Expressions are parsed and re-emitted, never passed through. Every path is chosen by editz (named by hash) and never by an agent.
2. **Whitelist, not denylist,** for filters, options, expression functions, ASS tags, SVG elements and attributes (the existing `svgsafe`), Python imports and role tools.
3. **Tier 2 runs only in `editz-fx`,** with no network, read-only inputs, a write-only output dir, limits, a non-root user (Docker/Podman) and a doctor self-test. It never runs on the host, never in the editz process (including the binary) and never in the SDK image.
4. **Prompt-injection hygiene.** Library rows shown to agents are inside `<untrusted_data>`. Text is capped and checked for control and bidi characters (as `TextCue` does today). Role prompts are instructions by design, so their power is bounded by enforced tools, budgets, fixed output contracts and `check_plan`, and never by the prompt itself.
5. **Import of `.editzpack`.** A pack is a zip with `pack.json` and `objects/...`. The importer:
   - refuses symlinks, absolute paths and `..` entries, and anything over 200 MB in total, 5,000 entries or a 100:1 compression ratio
   - recomputes every `content_sha256` and refuses a mismatch
   - re-runs G0 (schema, whitelist, sanitiser, AST) on every object
   - **ignores shipped previews and `validation.json`,** re-rendering and re-validating locally (G1–G9; G10 only if `--qa`)
   - imports everything as status `unreviewed`, with `origin: imported` and the pack hash
   - never imports review state unless `--with-reviews` is given, and even then never applies `favourite` or `kept` to a Tier 2 or role asset (those always start as `unreviewed`)
   - requires `--allow-tier2` / `--allow-roles` for those kinds, which are skipped otherwise

   Packs are unsigned for now (owner decision); trust comes from re-hashing, re-validating and re-rendering on import.
6. **Supply chain.** The `editz-fx` base image is pinned by digest and the wheels by hash (`--require-hashes`). `doctor` shows the image digest.
7. **Resource abuse.** Every render has a wall-clock timeout and output caps. The library has a size cap (`[library] max_bytes`, default 5 GB), and `editz library gc` follows the 30-day rule in §3.4 (rejected items and unused drafts only).

## 14. Cross-platform and binary

- **Identical behaviour.** The library path rule, `fcntl.flock` (available on both systems; Windows is out of scope), SQLite (stdlib), the NumPy synth, the expression parser, AST checks and ffmpeg filters are the same code on macOS and Linux. Calibrated cost coefficients differ by machine, but the caps are expressed per 1080p frame on the calibrated machine, so the gate means the same everywhere.
- **Runtimes.** On macOS: apple/container (native arm64 `editz-fx`, no Rosetta), else Docker (Colima, OrbStack, Desktop). On Linux: Docker, else Podman (rootless works; `--user` is mapped). The selection uses the existing `select_runtime`, and `[fx] runtime` can override it separately from `[sdk]`, so the SDK image can stay on Docker+qemu while fx runs natively.
- **Nuitka binary.** Tier 1, the library, synth, expansion, roles and review are core editz, compiled in, and use only NumPy and stdlib. The binary never imports agent code. Tier 2 needs the `editz-fx` image: `editz build-image --fx` builds it from the packaged Containerfile + `fxhost` (package resources, as `export-defs` does today). The image is always built locally; nothing is published to GHCR or any registry. `editz agents check` and `doctor` report "Tier 2: unavailable (no editz-fx image)" without failing.
- **CI.** `scripts/ci-local.sh` gains a `sandbox` suite: build `editz-fx`, run the fxhost self-test and the Tier 2 golden tests on the macOS host (apple/container) and in the Linux container job (Docker-in-Docker is not needed; the Linux leg runs the fx tests with the host's Docker when `EDITZ_CONTAINER=docker`). The binary smoke test checks `library list`, a Tier 1 preview and a synth render.

## 15. Testing strategy

| Layer | What | Where |
|---|---|---|
| Unit | expression parser (round-trip, canonical form, caps, every denied function, unicode/escape tricks); graph compiler (labels, escaping, frame invariance rules); manifest/hash canonicalisation; ref/lockfile resolution; ranking SQL; review-state replay; recipe op expansion; format checks; synth nodes (sample-exact lengths, seeds) | `tests/fx/`, `tests/library/` |
| Property | random valid ASTs and graphs serialise to strings ffmpeg accepts (`-f lavfi` dry graph parse) and re-parse identically; random packs never escape the import root | hypothesis-style generators, seeded |
| Security corpus | a fixtures folder of hostile payloads: `movie=`/`sendcmd` in every position, `;`/`,`/`[`/`'` injections in enums and labels, `time()`, `while`, 10 MB expressions, SVG XXE / `href` / `<script>`, ASS `\p`/`{\fn}`, zip-slip packs, symlink packs, dunder walks, `np.load(allow_pickle)` and audit-hook bypasses in processors. Each must fail at G0 or in the sandbox selftest | `tests/security/` (always runs) |
| Golden | built-in effects/transitions re-expressed as assets render byte-identical to v0.5.0's filter strings; seeded library assets render to stored hashes (per ffmpeg major) | `tests/golden/` |
| Gate | synthetic broken assets trip exactly their gate (black output, NaN, flicker, wrong frame count, nondeterministic, over cost) | `tests/gates/` |
| Sandbox (`-m sandbox`) | fxhost selftest; contract violations; timeout/oom kill by name; determinism; macOS apple/container + Linux docker/podman | local CI both legs |
| Agents | FakeRunner scripts: Director emits requests → Crafter drafts, previews, saves; budget exhaustion paths; fallback refs; dynamic role scheduling, patch application, skip-on-failure; export-defs with roles (`--check`) | `tests/agents/` |
| Live (opt-in) | one reel with `--invent normal` on each runner, capped at $2; checks ≥ 1 asset saved, reel exports, loudness compliant | `-m live_agents` etc. |

## 16. Milestones and issues

Every milestone lands as PRs that close their issues, with notes-only releases per the PR workflow. Labels follow the current scheme (`type:*`, `area:*`), and a new `area:library` label is added.

### v0.7.0: Library core + Tier 1 transitions, effects, filters, looks

1. **Asset manifest models and canonical hashing.** Add `editz/assetlib/models.py` with `Manifest`, `ParamSpec`, `Provenance`, `CostEstimate` and `AssetRef`, plus the JCS canonicalisation and `content_sha256` over manifest semantics + payload files. Unit tests cover canonical form stability, hash changes on any semantic edit, and refs with and without hash.
2. **Global library store, refs, lock and reviews log.** Implement the on-disk layout (`objects/`, `refs/`, `reviews.jsonl`, `attempts.jsonl`), the publish protocol (stage → fsync → rename, manifest last, flock), idempotent re-publish by hash, version increment, tombstones/trash, `[paths] library_dir` with the XDG default on both OSes, and the project overlay with `pins.json`.
3. **SQLite search index and ranking.** Build `index.sqlite` (rebuildable from the manifests) with FTS over title/description/tags, filters by kind/tier/status/mood, and the deterministic ranking formula. Rejected, deleted, blocked and unavailable rows are excluded in SQL. Add a `reindex` command and staleness detection.
4. **Expression parser and sanitiser (`editz/fx/expr.py`).** Write a recursive-descent parser for the ffmpeg-expr subset with the function allowlist, variable tables per context, caps (length/nodes/depth/ slots), canonical re-emission and the `p` → `P` compilation with a probe-render test. Ship the security corpus for expressions.
5. **Filter graph DSL, whitelist table and compiler (`editz/fx/graph.py`).** Add typed node params, generated labels, structural rules (acyclic, frame invariance, fan-in/out limits), the whitelist v1 table with bounds and cost classes, and serialisation into compose's `[r<i>]→[c<i>]` slot and the transition join graph.
6. **Seed built-ins as library assets.** Re-express dissolve/slide/zoom/blur, the whip extension point, and push_in/vignette_pulse/flash/glow/grain as `builtin` assets. Golden tests prove byte-identical filter strings and renders against v0.5.0. Built-in names become reserved.
7. **Look and graphics migration.** `editz library migrate` imports `luts/` as `look` assets and `graphics_dir` templates as `graphic` assets. `--look` and `Graphic.template` resolve through the library, and old folders stay readable. The LUT-distance dedup moves into the publish path.
8. **Validation gates G0–G9 and reference media.** Add the bundled synthetic reference clips, the gate runner (param-corner sampling, blackcheck, numeric sanity, flicker, endpoints, determinism, cost), `validation.json`, and `attempts.jsonl`. Each gate gets a synthetic failing fixture.
9. **Cost model and calibration.** Add static per-filter coefficients, `editz library calibrate`, per-kind caps in `[library.cost]`, measured-vs-estimated reporting, and the plan-level cost sum in `check_plan`.
10. **Authoring MCP tools + Crafter stage.** Add `library_search/show`, `asset_schema/draft/preview/validate/save/fork` as ToolSpecs on both runners and `mcp-serve`, image-budget accounting, `[library.authoring]` caps, the Crafter agent (prompt, binding, export-defs), `asset_requests` + `new:` placeholders + `fallback_ref`, and the invention budget with `--invent`.
11. **Plan schema: `Transition.type="asset"`, `Effects.stack`, reel `filters`, lockfile.** Add the additive `edit.py` changes, `editz expand` (resolution + `assets.lock.json` + `plan.expanded.json`), compose reading the expanded plan, and `editz schema plan` regenerated.
12. **Library CLI (list/show/preview/fav/keep/reject/rm/restore/diff/gc) and review page v1.** Add the commands, `gc [--dry-run]` with the 30-day rule for rejected items and unused drafts (never favourites, kept assets or lockfile-referenced hashes), the static `review/index.html` with previews and copy-to-clipboard actions, and the "New this run" panel on both checkpoint pages plus `--reject-asset`.
13. **G10 visual QA for assets.** Add the `asset_review` binding kind on a small model with a ≤ 4 image sheet, k-nearest assets for near-copy detection, the `qa-skipped` flag when skipped for budget, and ranking integration.

### v0.8.0: Recipes, formats, graphics and text styles as assets

1. **Recipe macro engine.** Add the closed op set, numeric op expressions over params and beat/clip variables, slot binding, conflict detection, `expansion.json` provenance, and `recipe_expand_preview`. Unit tests check that expansion is deterministic and keeps the frame count and cut times.
2. **Format schema and `check_plan` integration.** Add sections, shares, required cues, palettes and the `fits` metadata. The Director receives format digests, `plan.format` + `sections` are checked with section-level errors, and four seeded formats are added (hook→build→peak→outro, POV story, before/after, countdown).
3. **Seed recipes.** Add speed-ramp reveal, match cut on lean (uses camera roll hints + whip), tiny-planet intro (uses the new stereographic projection primitive from issue 7), and beat-drop whip montage, each with previews and golden expansions.
4. **Director authoring of recipes and formats.** Add prompt sections and worked examples, the `asset_request` justification check against the digest, and evals for the reuse rate when the library has fitting entries.
5. **Graphic kind v2: keyframed params in templates.** Animatable params with keyframes stored in the template manifest, the Crafter authoring SVG through `asset_draft`, double sanitisation, and preview sheets at fixed progress points.
6. **Text-style kind.** Add the whitelisted ASS override-tag animation program, its compilation to `\t()` tags, `CueStyle.animation` accepting refs, the built-in animations seeded as assets, and the security corpus for ASS.
7. **Little-planet / projection primitive in reframe.** Add `v360` stereographic output with a smooth transition to flat (camera keyframe `projection`), a plan primitive the tiny-planet recipe uses.

### v0.9.0: Sound design

1. **Synth interpreter (`editz/sfx.py`).** Add the node set, bounds, seeded noise, sample-exact durations (seconds or beats), the WAV cache, and determinism tests. NumPy only, and works in the binary.
2. **Seeded sound library.** Add whoosh-air/low, riser-soft/tension, impact-sub, hit-snap, glitch-tick and swell, with waveform previews and G8 checks.
3. **Plan `sfx` cues and anchors.** Add `SfxCue` with reel-time or anchor (`cut:`, `beat:`, `downbeat:`, `drop:`, `cue:`), `align` start/peak/end, and resolution during expansion.
4. **Auto-sfx pass.** Add whooshes on non-cut transitions, risers into ramp ends and impacts on flashes/drops, configured with `[sfx] auto`, written into the expanded plan and overridable by explicit cues.
5. **Sfx bus, sidechain ducking and master integration.** Add sample-accurate placement, the bus limiter, `sidechaincompress` on the music bed, and the mix into `audio._master` so −14 LUFS / −1 dBTP and the AAC retry loop are unchanged. `_silent` exports keep the bus and drop only the music bed.
6. **Audio QA checks.** compose.json reports sfx short-term loudness and overlaps, automatic QA issues, and the checkpoint page plays the sfx stem.
7. **Crafter sound authoring.** Add `asset_draft` for `sound` with an audio preview (waveform image + stats for the model), prompt guide and examples.

### v0.10.0: Tier 2 sandbox

1. **`editz-fx` image and `editz build-image --fx`.** Add a multi-arch Containerfile (python:3.12-slim by digest, hashed wheels), the `fxhost` harness as a package resource, and the build on apple/container, Docker and Podman. Doctor reports the digest.
2. **FxProfile run argv + doctor selftest.** First, verify whether apple/container can enforce no-network, a read-only root and a non-root user; if it can't, Tier 2 on macOS requires Docker/Colima and doctor says so. Then Add the network-none / read-only / user / pids / tmpfs flags per runtime, kill by name on timeout, the `fxhost selftest` (socket, write-outside, fork must fail), and Tier 2 disabled when any check fails.
3. **AST static checker.** Add the import allowlist, denied names and attributes, dunder rules and size caps, with the security corpus. Stdlib `ast` only (binary-safe).
4. **I/O contract and chunked runner.** Add the host-side decode to npy chunks, job.json, state carry, output contract checks, re-encode, and the render cache keyed by (asset hash, params, clip stamp).
5. **Determinism and failure reporting.** Add single-thread env, seeded rng per chunk, the double-run hash gate, structured failure results, path scrubbing and attempts logging.
6. **Tier 2 authoring path.** Add `engine: "python"` drafts with a required `tier2_reason`, previews through the sandbox, double counting against the invention budget, and the `[fx]` config section.
7. **Sandbox CI legs.** Add the `ci-local.sh` sandbox suite on macOS (apple/container) and Linux (Docker/Podman), and the binary smoke for "Tier 2 unavailable" behaviour.

### v0.11.0: Dynamic roles

1. **RoleSpec manifest and static validation.** Add the role model, `ROLE_TOOLS`, prompt caps and lint, fixed output contracts (`plan-patch`, `asset-requests`, `sfx-cues`, `notes`) and a FakeRunner dry-run gate.
2. **Hook points in the orchestrator.** Add `x-<slug>` stages at fixed hooks, deterministic ordering, per-role budgets and the `[roles] max_usd_share`, skip-on-failure, `--from x-<slug>`, and resumability.
3. **`role_draft` for the Director and role selection.** Add `plan.roles`, the invention budget for roles, and `[roles] enabled`.
4. **Plan-patch application.** Apply the closed op set to the expanded plan, re-run `check_plan`, keep patch provenance in `expansion.json`, and show it on the checkpoint page.
5. **Export dynamic roles to Claude Code and Codex.** Make `defs.py` iterate built-ins plus library roles, add `editz_x-<slug>` MCP servers, exports during interactive runs, `--check` drift, removal on reject, and the fallback that runs a role through the claude-code runner (headless `claude -p`) when the interactive session doesn't load new role files.
6. **Seed roles.** Add Motion Designer (graphics + text styles + effect stacks after the Cameraman) and Sound Designer (sfx cues before QA), with evals.
7. **Pack import/export.** Add `.editzpack` with zip-slip/symlink/size guards, re-hash, G0 re-check, local re-render and re-validation, status `unreviewed`, and the `--allow-tier2/--allow-roles/--with-reviews` flags.

## 17. Decisions

The owner approved the spec on 2026-10-20 and decided:

1. **Library location.** `${XDG_DATA_HOME:-~/.local/share}/editz/library` on both OSes.
2. **Default `--invent` is `low`.** Reuse first, invent when needed.
3. **Colorist looks.** All proposed looks go into the library as `unreviewed`.
4. **Per-asset visual QA (G10).** Yes: one cheap model call on still frames, counted against the run budget. It is skipped when the budget is exhausted, and the asset is then flagged `qa-skipped`.
5. **`editz-fx` image.** Always built locally (`editz build-image --fx`). Nothing is published to GHCR.
6. **Packs.** Unsigned for now. Import re-hashes, re-validates and re-renders everything.
7. **Tiny-planet.** The stereographic projection is in scope for v0.8.0.
8. **`_silent` exports keep the SFX.** Only the music bed is removed.
9. **Garbage collection.** `editz library gc [--dry-run]` deletes rejected items and unused drafts after 30 days. It never touches favourites or kept assets, or anything a lockfile references.
10. **Recipe conflicts.** At most one recipe per clip field. Recipes may target different fields of the same clip.
11. **Dynamic roles in an interactive session.** If Claude Code doesn't load new role files mid-session, the role runs through the claude-code runner as a subprocess (headless `claude -p`) with the generated definition.
12. **Native camera cost compatibility (confirmed during v0.7 implementation).** Preserve the existing
    packaged push-in and whip even when their spherical camera renderer exceeds the new filter limits.
    Report that native cost separately. All newly authored processing remains capped, including graph
    processing added to a native whip; this exception applies only to the verified packaged camera base.

13. **apple/container isolation (verified at the start of v0.10.0, 2026-10-31).** apple/container 1.5.0 enforces
    no network, a read-only root, a non-root user, dropped capabilities, CPU/memory limits and read-only bind mounts.
    Tier 2 on macOS runs on it natively and doesn't require Docker/Colima. It has no `--pids-limit` (`--ulimit nproc`
    is used) and no no-new-privileges flag (mitigated: no setuid binaries, empty capability bounding set).
    Measurements: `docs/tier2-sandbox.md`.
14. **A minimal `editz-fx` image.** NumPy and OpenCV-headless only (no SciPy, Pillow or scikit-image). The AST
    import allowlist is exactly what the image has.
