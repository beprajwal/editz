# Plan 5: Output formats (9:16 default, 16:9, 4:5, 1:1, 4:3, custom W:H) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Tracking:** GitHub beprajwal/editz#35, milestone `v0.3.0 — output formats (9:16 default, 16:9, 4:5, 1:1)`. The
implementation PR's description says `Closes #35` (put it in the PR body, not in a commit subject).

> **Must be rebased onto Plan 4 (bindings) before execution.** Plan 4 (v0.2.0: claude-code / codex /
> interactive runners, `editz mcp-serve`) lands first and turns every agent call into data (a `Binding` + the
> run's `scope` in a call file). Tasks 1–12 below are written and replayed against `main` @ 2afb502; Task 13 is
> the rebase onto Plan 4 and the integration it needs. Anchors that move under Plan 4: `editz/agents/cameraman.py`
> (`bind_cameraman`), `editz/agents/context.py` (`RunOptions.to_json/from_json`, `RunContext.reopen/scope`,
> `tools()`), `editz/agents/served.py` (`reopen`, `ServedCall`'s `ToolContext`), `editz/agents/qa.py`
> (`bind_qa`, `ctx.bound`), `editz/agents/tools.py` (`DOCS["stitched_view"]`), `editz/agents/orchestrator.py`
> (`Pipeline.reel`'s revisions/feedback loop), `editz/cli_agents.py` (`--resume`: `saved_flags`, `_same`,
> `resumed`), `editz/agents/defs.py` (`WHAT["cameraman"]`), `tests/agentfix.py` (`[agents] runner = "sdk"`).
> If `main` has the NumPy beats backend (PR #40) by then, `compose.prepare()` passes `cfg.music.beat_backend` to
> `beats_for` explicitly (Task 13 has the note and the B-NP1 tests to re-run).

**Goal:** 9:16 (1080×1920) stays the default, and one edit can also be made, end to end, in 16:9 (1920×1080),
4:5 (1080×1350), 1:1 (1080×1080), 4:3 (1440×1080) or any W:H: reframed, captioned, checked and exported per
format, with every 9:16-only project and plan working exactly as before.

**Architecture:**
- An output format ("aspect", `editz/aspects.py`) is `W:H` in lowest terms with a ratio between 1:3 and 3:1; its
  size is its `[output.sizes]` entry (even sides, 64–4096 px, within 1% of the ratio) or a derived size with a
  1080 short side. `ReelPlan.aspect` (default `"9:16"`) is the format the edit is composed for and
  `ReelPlan.formats` the extra ones; both are optional, so `version` stays 1.
- Platforms list the formats they take and a safe zone per format; `platforms.select_outputs()` says which
  platforms export each format (`reels`/`shorts`/`tiktok` 9:16, new `youtube` 16:9, `feed` 4:5 + 1:1, `master`
  any format) and refuses combinations that don't fit (`shorts` with only 16:9).
- One camera path serves every format: a keyframe's `fov` stays "the horizontal field of a 9:16 frame", every
  format keeps that frame's vertical field of view (`camera.lens`, h_fov capped at 120°), and `camera.json` may
  give a format its own keyframes (`overrides`). `editz.framing` detects a subject the shared path loses in another
  format; the Cameraman must then override that format.
- Reframe and compose publish one generation per format (`reframe/` + `reframe-16x9/`, `compose/` +
  `compose-16x9/`), each with its own fingerprint (other formats are not part of it), so adding or changing one
  format never re-renders another. Captions are laid out per format on that format's own frames, safe zone and
  projected subjects; text sizes scale with each format's short side. Export writes one file per (platform,
  format) into one generation, hard-links unchanged files, and fails rather than publish a subset.
- Agents: `editz run --aspects 9:16,16:9,4:5` (first = composed for). The Director's plans get the formats, the
  Cameraman sees and may override them, QA sees every format's draft (a minimum of frames each) and its verdict
  is tied to every current draft; checkpoint 2 shows every format.

**Tech Stack:** Python 3.12, pydantic 2 (strict models), typer, ffmpeg 9 (`v360`, `sendcmd`, libass via
Homebrew `ffmpeg-full`), numpy, pytest. No new dependency.

---

## Builds on Plans 2c, 2d and 3 (read this first)

- **Branch.** Written on `plan-5-doc` from `main` @ 2afb502 (Plans 1, 2a–2d and 3 merged, plus PR #12). The suite
  there: `895 passed, 18 skipped` (`uv sync --extra agents`; `uv run pytest -q`).
- **How this plan was checked.** The feature was implemented first on a scratch clone of `main` @ 2afb502 (TDD,
  real ffmpeg renders for every claim below), one commit per task. This document was generated from those
  commits and then **replayed by a script on a fresh clone of `main` @ 2afb502**: every `Create`/`replace` block
  applied exactly (each anchor occurs once), every "verify they fail" command failed and every "run the tests"
  command passed with the output shown, every commit left a clean tree, and the replayed tree is byte-identical
  to the implementation. **The suite ends at `995 passed, 19 skipped`.** The real-sample run (Task 12) was run once locally on
  `~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv`: 9:16 + 16:9 + 4:5 from one edit, all five
  files conforming (the sample is never committed). Task 13 was checked separately: the Plan 5 commits applied
  onto Plan 4's implementation (`plan-4` @ 59d010f), resolved and integrated as written there; that tree's suite
  ends at `1092 passed, 21 skipped`.
- **Review findings folded in** (an independent reviewer ran repro tests against the prototype; each is a test
  here): explicit caption sizes must not depend on another format's size (P5-C1, Task 8); QA must actually see
  `qa_min_frames_per_format` frames of every format (P5-Q1, Task 11); a secondary format's duration cap is a
  blocking QA issue, QA send-backs name the format, and a changed `[output.sizes]` entry re-renders that format
  instead of upscaling an old draft (P5-QA-CAP, P5-QA-ASPECT, P5-RENDER-SIZE, Tasks 9 and 11); bindings carry
  the formats (Task 13).
- **APIs used** (as merged): `edit.ReelPlan`, `CameraPath`, `CameraFile`, `Keyframe`, `TextCue`, `Placed`,
  `CueStyle`, `load_plan`, `save_model`, `schema`; `camera.Pose`, `poses_for`, `d_fov`, `v360_filter`,
  `sendcmd_script`, `frame_point`; `views.View`, `angles_to_flat`; `reframe.run_reframe`, `fingerprint`,
  `render_clip`, `reframe_cmd`, `load_reframed`, `frame_times`; `compose.run_compose`, `load_draft`,
  `plan_digest`, `_write_back`; `captions.build_captions`, `subject_lookup`, `load_tracks`;
  `placement._interp`, `subject_boxes`; `ass.min_size`, `default_size`, `layout`; `textpreview.text_preview`;
  `export.run_export`, `export_current`, `check`, `video_filter`, `export_cmd`; `platforms.select_platforms`,
  `safe_zone_for`, `safe_rect`; `config.Config`, `PlatformConfig`, `SafeZone`, `ReframeConfig`,
  `AgentsConfig`; `agents.context.RunOptions`, `RunContext`; `agents.tools.ToolContext`, `stitched_view_tool`;
  `agents.cameraman.run_cameraman`; `agents.qa.run_qa`, `static_issues`; `agents.orchestrator.Pipeline`,
  `Engines`; `agents.review.draft_page`; tests' `reelfix`, `media`, `agentfix`, `fontfix`, `images`.

## Facts this plan relies on (checked 2026-10-19)

- **v360 and d_fov** (ffmpeg 9.0.2): one `d_fov` command sets the zoom for any output aspect; v360 derives h_fov
  and v_fov from it and `w`/`h`. Rendering a test pattern at 384×216, 216×270, 216×216 and 288×216 with the
  `d_fov` editz sends and with explicit `h_fov`/`v_fov` from `camera.lens()` gives the same frame (mean absolute
  difference < 1/255; Task 4's `test_one_d_fov_command_frames_like_explicit_h_and_v`).
- **Which field of view to keep.** Renders of the real X5 sample (rider at yaw −23°) at keyframe fov 70:
  - keeping the *short side's* field (16:9 = the 9:16 shot turned sideways: v 70°, h 102.5°) cuts the helmet off
    in 16:9: subjects framed for 9:16 are 1.46× taller relative to the frame;
  - keeping the *vertical* field (9:16's 102.4°) shows the same subject height in every format; 4:5 (h 89.8°),
    1:1 (102.4°) and 4:3 (117.9°) look natural; 16:9 would be 131.4° wide, visibly stretched at the edges, so h_fov
    is capped at 120° (the widest 9:16 shot a keyframe may ask for), which narrows 16:9's vertical field to 88.5°.
  Decision: keep the vertical field, cap h_fov at 120°. Off-centre markers (yaw ±25°, pitch 30°/−40°) land where
  `camera.frame_point` predicts in every format within 1.5 px (Task 4).
- **A 9:16 frame is unchanged.** For a 9:16 frame `lens()` takes the pre-Plan-5 formulas: the v360 filter string
  and the whole sendcmd script for a test path are byte-identical to `main` @ 2afb502's (SHA-256 of the script
  pinned in Task 4), and decoded frames of a v1 plan's reframe equal those of the pre-Plan-5 filter (Task 6).
- **Sources for the new presets:**
  - YouTube recommended upload encoding settings (support.google.com/youtube/answer/1722171): MP4 with moov first,
    H.264 High, progressive, 2 consecutive B-frames, closed GOP of half the frame rate, 4:2:0, 1080p SDR 8 Mbps at
    24–30 fps / 12 Mbps at 48–60 fps, AAC-LC 48 kHz stereo at 384 kbps. editz's preset: 12 Mbps, 384 kbps.
  - YouTube upload length (answer/71673): 15 minutes by default, longer only for verified accounts → `youtube`
    `max_duration_s = 900`.
  - Feed posts: 4:5 at 1080×1350 and 1:1 at 1080×1080 are the common feed sizes (third-party guides; Instagram's
    help pages were not reachable). Instagram's profile grid has cropped thumbnails to 3:4 since January 2025
    (third-party guides), i.e. ~3% off each side of a 4:5 post. X allows 2 min 20 s (140 s) without Premium
    (third-party guides; help.x.com refused automated reads) → `feed` `max_duration_s = 140`, the shortest of the
    usual feed targets.
  - Safe zones outside 9:16 are **estimates**: SMPTE ST 2046-1's safe title area is 90% of the width and height
    (5% margins; also Netflix's guidance); `youtube` adds 7% at the bottom for the player's progress bar and
    controls; `feed` 4:5 adds 3% left/right for the grid crop; 1:1 and `master` use the 5% margins. All are
    `config.toml` keys.

## Key decisions

1. **9:16 is the default everywhere and is byte-for-byte unchanged.** No `aspect` means 9:16; 9:16 keeps
   `reels/<n>/reframe/`, `compose/` and its file names (`reels.mp4`); its v360 maths is the old code path.
2. **Schema: keep `version: 1`, add optional fields.** `ReelPlan.aspect` (default `"9:16"`), `ReelPlan.formats`,
   `CameraPath.overrides`, `TextCue.placements`. Every existing v1 file loads and means exactly what it meant
   (a test pins it); an older editz refuses the new keys loudly (`extra="forbid"`), never misreads them. Bumping
   the version would force rewriting every plan and the agents' prompts for no change in meaning.
3. **A plan file says its own formats; config only chooses for new plans.** `[output] default_aspect` is what
   `editz run` plans for without `--aspects`; a plan without `aspect` is 9:16 whatever the config says.
4. **Sizes live in one table.** `[output.sizes]` (merged with defaults) replaces `[reframe] width/height` and the
   per-platform `width/height`; a config that still has them gets a message saying where they went.
5. **FOV rule.** Keyframe `fov` = horizontal field of a 9:16 frame; every format keeps that frame's vertical field
   (h_fov = 2·atan(tan(v/2)·W/H)), capped at 120° (then the vertical field narrows; capped frames are counted in
   meta.json and printed). One path for all formats, optional per-format `overrides`.
6. **An infeasible shared path is detected, not silently "fixed".** `editz.framing.lost_subjects` finds tracked
   subjects the main format shows but another format loses (a narrower format, or 16:9 losing height to the cap).
   compose reports them (`framing`), QA turns them into Cameraman issues, and the Cameraman's own check refuses a
   path that loses a subject for more than 10% of a clip until it gives that format `overrides`. editz never
   re-centres on its own: that would change the shot the Cameraman chose.
7. **Every format has its own identity.** Per-format generations and fingerprints (the format's camera path
   without other formats' overrides, its size, its zones, its placements); plan fields of other formats are left
   out. Adding 16:9 reuses the 9:16 clips and draft; resizing 16:9 re-renders only 16:9; a changed size is never
   upscaled from an old draft (export refuses it, and `editz run` re-renders it).
8. **Text sizes scale with each format's own short side** (`ass.reference_height`): the same size in 9:16, 4:5 and
   1:1 at a 1080 short side, 56 px captions (5% of the height) in 1080p 16:9. An explicit style size is px at a
   1080 short side, so no format's text depends on another format's size (P5-C1).
9. **Platforms × formats are validated.** Named platforms export every format they take; a platform that takes
   none of the formats, or a format no platform takes, is an error. Default per format: 9:16 → reels, shorts,
   tiktok; 16:9 → youtube; 4:5, 1:1 → feed; others → master. Files: the platform's own format keeps the plain
   name, another gets the slug (`feed-1x1.mp4`, `master-4x3.mp4`).
10. **QA sees every format and never passes on too little.** The image budget is split per format (remainder to
    the main one); fewer than `[agents] qa_min_frames_per_format` (3) per format — by budget or by what could
    actually be sampled — fails before the call. qa.json records each format's draft fingerprint: a new format or
    a changed draft means QA again (a look picked at checkpoint 2 is the one exception, as in Plan 3).
11. **No silent subset.** Every stage checks every requested format: a missing reframe/draft/export file makes that
    stage run again (only the missing format is rendered); an export with a format that has no current draft
    fails.
12. **Agents stay localized** (Plan 4 rewrites the runners, not the prompts' content): prompt text, the task
    texts, one schema field per agent, and the options/context plumbing. Task 13 moves the Cameraman's format
    rules into Plan 4's binder and puts the formats into the call file's scope.

**Out of scope:** letterboxing/pillarboxing a format from another one's pixels (every format is rendered from the
sphere), per-format edits (different clips or music per format), per-format text (different words), vertical
video for platforms' landscape slots, HDR.

---

## File Structure

```
editz/
  aspects.py           # NEW: aspect parsing/normalising, slug, sizes (derived), fit_long
  config.py            # MODIFY: [output] (default_aspect, short_side, sizes), PlatformConfig aspects/safe_zones,
                       #         youtube/feed/master presets, moved-size messages, [agents] qa_min_frames_per_format
  platforms.py         # MODIFY: select_outputs, shortest_cap, output_key/output_stem, safe_zone_for(aspect)
  edit.py              # MODIFY: ReelPlan.aspect/formats/outputs()/placed_in(), CameraPath.overrides,
                       #         TextCue.placements, CueStyle.size meaning
  camera.py            # MODIFY: Lens, lens(), path_for(), capped_frames(), MAX_H_FOV; d_fov/frame_point per format
  framing.py           # NEW: lost_subjects (a shared path that loses a subject in another format)
  reframe.py           # MODIFY: per-format generations, run_reframe_all, aspect-aware fingerprint and meta
  ass.py               # MODIFY: reference_height (text scales with the short side)
  textpreview.py       # MODIFY: short-side sizes, aspect in the report
  captions.py          # MODIFY: per-format placements, subjects through the format's path, format-local sizes
  compose.py           # MODIFY: per-format generations, run_compose_all, framing report, write-back per format
  export.py            # MODIFY: one file per (platform, format), reuse, plan_outputs, no subsets, no upscaling
  cli.py               # MODIFY: text-preview --aspect
  cli_reel.py          # MODIFY: --aspects/--aspect on reframe, compose, export
  cli_agents.py        # MODIFY: editz run --aspects
  agents/
    context.py         # MODIFY: RunOptions.aspects, RunContext.aspects/outputs, cap and tool context per format
    tools.py           # MODIFY: ToolContext.aspect; text_preview and stitched_view per format
    director.py        # MODIFY: plans get aspect/formats; task text names the formats
    cameraman.py       # MODIFY: overrides, framing check, formats in the task and the view tool
    schemas.py         # MODIFY: ClipCamera.overrides, QAIssue.aspect
    qa.py              # MODIFY: every format's frames and checks, frame quotas, verdict tied to drafts, restamp
    review.py          # MODIFY: checkpoint 2 shows every format
    orchestrator.py    # MODIFY: per-format engines, done() per format, sync_formats, SAME_EDIT, send-back aspect
    prompts/*.md       # MODIFY: _common, director, cameraman, qa
tests/
  test_aspects.py test_edit_formats.py test_camera_formats.py test_framing.py test_reframe_formats.py
  test_textpreview_formats.py test_compose_formats.py test_export_formats.py test_cli_reel_formats.py
  test_agents_formats.py test_agents_formats_resume.py              # NEW
  agentfix.py test_*.py (fixtures that set [reframe] width/height)   # MODIFY
config.toml README.md docs/superpowers/specs/2026-10-18-editz-design.md   # MODIFY
```

**Project layout added:**

```
projects/<name>/reels/<n>/
  reframe/ reframe-16x9/ reframe-4x5/ ...     # one generation per format (9:16 keeps reframe/)
  compose/ compose-16x9/ ...                  # one draft per format
  final/gen-<k>/{reels,shorts,tiktok,youtube,feed,feed-1x1,master-4x3}[_silent].mp4, export.json (aspects, outputs)
  qa/frames/ qa/frames-16x9/                  # QA's samples per format
  qa.json                                     # + "drafts": {format: compose fingerprint}
```

**Commands to know:** `uv run pytest -q` (everything); `uv run pytest tests/test_*formats*.py -q` (this plan);
`EDITZ_SAMPLE_INSV=~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv uv run pytest
tests/test_reel_sample.py -k three_formats -v` (the real sample, local only); `editz reframe|compose|export <p>
[--aspects 9:16,16:9]`; `editz run <p> --aspects 9:16,16:9,4:5`; `editz text-preview still.png --aspect 16:9 ...`.

## Tasks

### Task 1: Output formats in config: aspects, `[output]` sizes, per-format platform zones, new presets

**Files:**
- Create: `editz/aspects.py`
- Modify: `editz/compose.py`
- Modify: `editz/config.py`
- Modify: `editz/export.py`
- Modify: `editz/reframe.py`
- Modify: `tests/agentfix.py` (test)
- Create: `tests/test_aspects.py` (test)
- Modify: `tests/test_cli_reel.py` (test)
- Modify: `tests/test_compose.py` (test)
- Modify: `tests/test_config_2c.py` (test)
- Modify: `tests/test_config_2d.py` (test)
- Modify: `tests/test_export.py` (test)
- Modify: `tests/test_platforms.py` (test)
- Modify: `tests/test_reel_sample.py` (test)
- Modify: `tests/test_reframe.py` (test)

- [ ] **Step 1: Decisions**

- **An aspect** is `"W:H"` (width:height), each side 1–99, ratio 1:3..3:1, stored in lowest terms (`"32:18"` →
  `"16:9"`, `"21:9"` → `"7:3"`) so there is one key per format. `slug("16:9") == "16x9"` names folders and files.
- **Sizes** move to one table, `[output.sizes]` (`"16:9" = "1920x1080"`, merged with the defaults, even sides,
  64–4096 px, within 1% of the ratio). A format without an entry gets a 1080 (`[output] short_side`) short side:
  `7:3` → 2520×1080. `[reframe] width/height` and `[platforms.<name>] width/height` are gone; a config that
  still has them fails with a message naming `[output.sizes]`. Export's target size is the format's size, so
  `export.video_filter` and `export.check` take the target explicitly (still 9:16 here; Task 9 makes it per format).
- **Platforms take formats.** `PlatformConfig.aspects` (default `["9:16"]`, or `"any"`), `safe_zone` at its first
  (native) format, `safe_zones` for the others (exactly `aspects[1:]`); `zone()`, `supports()`, `native()`.
  Merging keeps the 2c rule: one key overrides one value.
- **New presets** (sources in "Facts" above): `youtube` (16:9, 900 s, 384 kbps audio, zone 5/12/5/5%), `feed`
  (4:5 + 1:1, 140 s, zones 5/5/8/8% and 5%), `master` (any format, 3600 s, 5%).
- Test fixtures that set `[reframe] width/height` or a platform's width/height switch to `[output.sizes]`
  (`tests/agentfix.py`, `test_reframe.py`, `test_compose.py`, `test_export.py`, `test_cli_reel.py`,
  `test_reel_sample.py`); the 9:16 behaviour they check is unchanged.

- [ ] **Step 2: Write the failing tests**

In `tests/agentfix.py`, replace:

```python
from editz.config import AgentsConfig, Config, PathsConfig, PlacementConfig, ReframeConfig
```

with:

```python
from editz.config import AgentsConfig, Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
```

Then replace:

```python
        reframe=ReframeConfig(width=216, height=384, interp="line", preset="ultrafast"),
        placement=PlacementConfig(analysis_width=108),
        agents=AgentsConfig(length_tolerance_s=1.5, **agents),
        platforms={"reels": {"width": 216, "height": 384, "video_kbps": 600}},
```

with:

```python
        output=OutputConfig(sizes={"9:16": "216x384"}),
        reframe=ReframeConfig(interp="line", preset="ultrafast"),
        placement=PlacementConfig(analysis_width=108),
        agents=AgentsConfig(length_tolerance_s=1.5, **agents),
        platforms={"reels": {"video_kbps": 600}},
```

Then replace:

```python
[reframe]
width = 216
height = 384
```

with:

```python
[output.sizes]
"9:16" = "216x384"
[reframe]
```

Then replace:

```python
[platforms.reels]
width = 216
height = 384
video_kbps = 600
```

with:

```python
[platforms.reels]
video_kbps = 600
```

Create `tests/test_aspects.py`:

```python
from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.aspects import AspectError, check_aspect, derived_size, parse_aspects, slug
from editz.config import Config, OutputConfig, PlatformConfig, SafeZone, load_config

ZONE = SafeZone(top=0.1, bottom=0.1, left=0.1, right=0.1)


def test_aspects_are_checked_and_normalised():
    assert [check_aspect(a) for a in ("9:16", "16:9", "4:5", "1:1", "4:3")] == ["9:16", "16:9", "4:5", "1:1", "4:3"]
    assert check_aspect("32:18") == "16:9" and check_aspect("21:9") == "7:3"  # one key per format
    assert parse_aspects("9:16, 16:9,9:16,4:5") == ["9:16", "16:9", "4:5"]
    assert slug("16:9") == "16x9"
    for bad in ("16x9", "0:9", "16:", "100:1", "4:1", "1:4", "", "a:b"):
        with pytest.raises(AspectError):
            check_aspect(bad)
    with pytest.raises(AspectError, match="at least one"):
        parse_aspects(" , ")


def test_output_sizes_default_and_derived():
    out = OutputConfig()
    assert out.default_aspect == "9:16"
    assert [out.size(a) for a in ("9:16", "16:9", "4:5", "1:1", "4:3")] == [
        (1080, 1920), (1920, 1080), (1080, 1350), (1080, 1080), (1440, 1080)]
    assert out.size("7:3") == (2520, 1080) == derived_size("7:3", 1080)  # custom W:H: short side 1080, even
    assert out.size("2:3") == (1080, 1620) and derived_size("5:7", 1080) == (1080, 1512)


def test_output_sizes_in_toml(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[output]\ndefault_aspect = "16:9"\nshort_side = 720\n[output.sizes]\n"16:9" = "1280x720"\n')
    cfg = load_config(p)
    assert cfg.output.default_aspect == "16:9" and cfg.output.size("16:9") == (1280, 720)
    assert cfg.output.size("9:16") == (1080, 1920) and cfg.output.size("7:3") == (1680, 720)


@pytest.mark.parametrize("sizes", [{"16:9": "1920x1081"}, {"16:9": "1080x1920"}, {"16:9": "1920"},
                                   {"1:1": "32x32"}, {"1:1": "5000x5000"}, {"16:9": "1280x720", "32:18": "1920x1080"}])
def test_bad_sizes_are_rejected(sizes):
    with pytest.raises(ValidationError):
        OutputConfig(sizes=sizes)


@pytest.mark.parametrize(("body", "where"), [("[reframe]\nwidth = 1080\n", r"\[reframe\] width/height moved"),
                                             ("[platforms.reels]\nheight = 1920\n", r"\[platforms.reels\]")])
def test_moved_size_keys_say_where_they_went(tmp_path: Path, body: str, where: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError, match=where + r".*\[output.sizes\]"):
        load_config(p)


def test_platform_formats_and_zones():
    p = Config().platforms
    assert {n: p[n].aspects for n in p} == {"reels": ["9:16"], "shorts": ["9:16"], "tiktok": ["9:16"],
                                            "youtube": ["16:9"], "feed": ["4:5", "1:1"], "master": "any"}
    assert (p["youtube"].max_duration_s, p["youtube"].audio_kbps, p["feed"].max_duration_s) == (900, 384, 140)
    assert p["feed"].zone("4:5").left == 0.08 and p["feed"].zone("1:1").left == 0.05
    assert p["feed"].native("4:5") and not p["feed"].native("1:1") and not p["master"].native("9:16")
    assert p["master"].supports("7:3") and p["master"].zone("7:3").top == 0.05
    assert not p["shorts"].supports("16:9")
    with pytest.raises(ValueError, match="takes 9:16, not 16:9"):
        p["shorts"].zone("16:9")


def test_platform_zone_overrides_merge(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text('[platforms.feed.safe_zones."1:1"]\ntop = 0.2\n[platforms.youtube.safe_zone]\nbottom = 0.2\n')
    cfg = load_config(path)
    assert cfg.platforms["feed"].zone("1:1") == SafeZone(top=0.2, bottom=0.05, left=0.05, right=0.05)
    assert cfg.platforms["youtube"].zone("16:9").bottom == 0.2 and cfg.platforms["youtube"].zone("16:9").top == 0.05
    path.write_text('[platforms.feed]\naspects = ["4:5"]\n')
    assert load_config(path).platforms["feed"].safe_zones == {}  # its 1:1 zone went with the format


def test_platform_zones_must_match_its_formats():
    with pytest.raises(ValidationError, match="missing: \\['1:1'\\]"):
        PlatformConfig(aspects=["4:5", "1:1"], safe_zone=ZONE)
    with pytest.raises(ValidationError, match="not in aspects: \\['16:9'\\]"):
        PlatformConfig(safe_zone=ZONE, safe_zones={"16:9": ZONE})
    with pytest.raises(ValidationError, match="must not repeat"):
        PlatformConfig(aspects=["9:16", "9:16"], safe_zone=ZONE, safe_zones={"9:16": ZONE})
    with pytest.raises(ValidationError, match="drop safe_zones"):
        PlatformConfig(aspects="any", safe_zone=ZONE, safe_zones={"16:9": ZONE})
    assert PlatformConfig(safe_zone=ZONE).aspects == ["9:16"]  # a platform without aspects is vertical
```

In `tests/test_cli_reel.py`, replace:

```python
        '[reframe]\nwidth = 216\nheight = 384\ninterp = "line"\npreset = "ultrafast"\n')
```

with:

```python
        '[output.sizes]\n"9:16" = "216x384"\n[reframe]\ninterp = "line"\npreset = "ultrafast"\n')
```

In `tests/test_compose.py`, replace:

```python
from editz.config import Config, PathsConfig, PlacementConfig, ReframeConfig
```

with:

```python
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
```

Then replace:

```python
                  reframe=ReframeConfig(width=216, height=384, interp="line", preset="ultrafast"),
```

with:

```python
                  output=OutputConfig(sizes={"9:16": "216x384"}),
                  reframe=ReframeConfig(interp="line", preset="ultrafast"),
```

In `tests/test_config_2c.py`, replace:

```python
    assert sorted(zones) == ["reels", "shorts", "tiktok"]
```

with:

```python
    assert sorted(zones) == ["feed", "master", "reels", "shorts", "tiktok", "youtube"]  # Plan 5 added three
```

In `tests/test_config_2d.py`, replace:

```python
        assert (pc.width, pc.height, pc.fps, pc.video_kbps, pc.level) == (1080, 1920, "source", 12000, "4.1")
```

with:

```python
        assert (pc.aspects, pc.fps, pc.video_kbps, pc.level) == (["9:16"], "source", 12000, "4.1")
```

Then replace:

```python
    assert (cfg.reframe.width, cfg.reframe.height, cfg.reframe.interp) == (1080, 1920, "cubic")
```

with:

```python
    assert (cfg.output.size("9:16"), cfg.reframe.interp) == ((1080, 1920), "cubic")
```

In `tests/test_export.py`, replace:

```python
from editz.config import Config, PathsConfig, PlacementConfig, PlatformConfig, ReframeConfig, SafeZone
```

with:

```python
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, PlatformConfig, ReframeConfig, SafeZone
```

Then replace:

```python
    assert video_filter((1080, 1920), 30, p) == "format=yuv420p"  # fps "source": never re-timed
    assert video_filter((216, 384), 25, p) == "scale=1080:1920:flags=lanczos,setsar=1,format=yuv420p"
    thirty = PlatformConfig(safe_zone=ZONE, fps=30)  # an explicit rate converts (25 -> 30 repeats frames)
    assert video_filter((1080, 1920), 25, thirty) == "fps=30,format=yuv420p"
    assert out_fps(p, 25) == 25 and out_fps(thirty, 25) == 30
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, (1080, 1920), 30, None)
    for pair in (("-profile:v", "high"), ("-level:v", "4.1"), ("-b:v", "12000k"), ("-maxrate", "18000k"),
                 ("-bufsize", "24000k"), ("-g", "15"), ("-bf", "2"), ("-b:a", "192k"), ("-ar", "48000"),
                 ("-movflags", "+faststart")):
        assert cmd[cmd.index(pair[0]) + 1] == pair[1], pair
    assert "0:a:0" in cmd  # the draft's own (already normalised) music
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, (1080, 1920), 30, Path("a.m4a"))
```

with:

```python
    full = (1080, 1920)
    assert video_filter(full, 30, p, full) == "format=yuv420p"  # fps "source": never re-timed
    assert video_filter((216, 384), 25, p, full) == "scale=1080:1920:flags=lanczos,setsar=1,format=yuv420p"
    thirty = PlatformConfig(safe_zone=ZONE, fps=30)  # an explicit rate converts (25 -> 30 repeats frames)
    assert video_filter(full, 25, thirty, full) == "fps=30,format=yuv420p"
    assert out_fps(p, 25) == 25 and out_fps(thirty, 25) == 30
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, full, 30, None, full)
    for pair in (("-profile:v", "high"), ("-level:v", "4.1"), ("-b:v", "12000k"), ("-maxrate", "18000k"),
                 ("-bufsize", "24000k"), ("-g", "15"), ("-bf", "2"), ("-b:a", "192k"), ("-ar", "48000"),
                 ("-movflags", "+faststart")):
        assert cmd[cmd.index(pair[0]) + 1] == pair[1], pair
    assert "0:a:0" in cmd  # the draft's own (already normalised) music
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, full, 30, Path("a.m4a"), full)
```

Then replace:

```python
    square = PlatformConfig(safe_zone=ZONE, width=720, height=1280, fps=25, loudness_lufs=-16.0,
                            filename="vertical-25")
    project, cfg = _drafted(tmp_path, platforms={"custom": square})
```

with:

```python
    square = PlatformConfig(safe_zone=ZONE, fps=25, loudness_lufs=-16.0, filename="vertical-25")
    project, cfg = _drafted(tmp_path, platforms={"custom": square}, output=OutputConfig(sizes={"9:16": "720x1280"}))
```

Then replace:

```python
                 reframe=ReframeConfig(width=216, height=384, interp="line", preset="ultrafast"))
```

with:

```python
                 output=OutputConfig(sizes={"9:16": "216x384"}), reframe=ReframeConfig(interp="line", preset="ultrafast"))
```

Then replace:

```python
    got = check(file, tight, 4.0, False, 30)
```

with:

```python
    got = check(file, tight, (1080, 1920), 4.0, False, 30)
```

In `tests/test_platforms.py`, replace:

```python
    with pytest.raises(PlatformError, match="unknown platform.*snapchat.*configured: reels, shorts, tiktok"):
```

with:

```python
    with pytest.raises(PlatformError, match="unknown platform.*snapchat.*configured: feed, master, reels, shorts, tiktok, youtube"):
```

In `tests/test_reel_sample.py`, replace:

```python
    from editz.config import ReframeConfig
```

with:

```python
    from editz.config import OutputConfig, ReframeConfig
```

Then replace:

```python
                 reframe=ReframeConfig(width=540, height=960, preset="ultrafast"))
```

with:

```python
                 output=OutputConfig(sizes={"9:16": "540x960"}), reframe=ReframeConfig(preset="ultrafast"))
```

In `tests/test_reframe.py`, replace:

```python
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath
from editz.raster import run_bytes
from editz.reel import ClipInput
from editz.reframe import ReframeError, frame_times, load_reframed, reframe_cmd, run_reframe

CFG = Config(reframe=ReframeConfig(width=216, height=384, interp="line", preset="ultrafast"))
```

with:

```python
from editz.config import Config, OutputConfig, ReframeConfig
from editz.edit import CameraPath
from editz.raster import run_bytes
from editz.reel import ClipInput
from editz.reframe import ReframeError, frame_times, load_reframed, reframe_cmd, run_reframe

CFG = Config(output=OutputConfig(sizes={"9:16": "216x384"}), reframe=ReframeConfig(interp="line", preset="ultrafast"))
```

Then replace:

```python
    cmd = reframe_cmd(_inp("frames"), pose, CFG.reframe, Path("/o/a.mp4"), Path("/t/camera.cmd"), Path("/t/frames"))
    assert cmd[cmd.index("-framerate") + 1] == "10" and cmd[cmd.index("-i") + 1] == "/t/frames/%06d.jpg"
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("sendcmd=f=/t/camera.cmd,v360@cam=e:flat:yaw=-20:pitch=0:roll=0:")
    assert vf.endswith(":w=216:h=384:reset_rot=1:interp=line,scale=out_range=tv,format=yuv420p")
    assert cmd[cmd.index("-frames:v") + 1] == "20" and "-an" in cmd
    cmd = reframe_cmd(_inp("video"), pose, CFG.reframe, Path("/o/a.mp4"), None, None)
```

with:

```python
    cmd = reframe_cmd(_inp("frames"), pose, CFG.reframe, (216, 384), Path("/o/a.mp4"), Path("/t/camera.cmd"),
                      Path("/t/frames"))
    assert cmd[cmd.index("-framerate") + 1] == "10" and cmd[cmd.index("-i") + 1] == "/t/frames/%06d.jpg"
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("sendcmd=f=/t/camera.cmd,v360@cam=e:flat:yaw=-20:pitch=0:roll=0:")
    assert vf.endswith(":w=216:h=384:reset_rot=1:interp=line,scale=out_range=tv,format=yuv420p")
    assert cmd[cmd.index("-frames:v") + 1] == "20" and "-an" in cmd
    cmd = reframe_cmd(_inp("video"), pose, CFG.reframe, (216, 384), Path("/o/a.mp4"), None, None)
```

Then replace:

```python
        render_clip(inp, path, CFG.reframe, tmp_path / "a.mp4")
```

with:

```python
        render_clip(inp, path, CFG.reframe, (216, 384), tmp_path / "a.mp4")
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_aspects.py tests/test_config_2c.py tests/test_config_2d.py tests/test_platforms.py tests/test_reframe.py tests/test_export.py tests/test_cli_reel.py -q`

Expected: FAIL (`ModuleNotFoundError: No module named 'editz.aspects'`)

- [ ] **Step 4: Implement**

Create `editz/aspects.py`:

```python
"""Output formats ("aspects"): 9:16 is the default; 16:9, 4:5, 1:1, 4:3 and any custom W:H also work.

An aspect is written "W:H" (width:height), each side 1..99, with a ratio between 1:3 and 3:1; it is stored in
lowest terms, so "32:18" is "16:9" and "21:9" is "7:3" (one key per format). Its pixel size is its
[output.sizes] entry (defaults below), else derived: the short side is [output] short_side (1080) and the long
side follows the ratio, rounded to an even number.
Folders and file names use the slug ("16x9"), since ":" is not portable in paths.
"""
import math
import re
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, StringConstraints

DEFAULT_ASPECT = "9:16"
DEFAULT_SIZES: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920), "16:9": (1920, 1080), "4:5": (1080, 1350), "1:1": (1080, 1080), "4:3": (1440, 1080),
}
MIN_RATIO, MAX_RATIO = 1 / 3, 3.0
MIN_SIDE, MAX_SIDE = 64, 4096  # pixels, each side of an output frame (even)
SIZE_TOLERANCE = 0.01  # a size may differ from its aspect's exact ratio by 1% (even-pixel rounding)


class AspectError(ValueError):
    pass


def parse_aspect(text: str) -> tuple[int, int]:
    """'16:9' -> (16, 9) and '21:9' -> (7, 3): lowest terms, ratio 1:3..3:1."""
    m = re.fullmatch(r"([1-9][0-9]?):([1-9][0-9]?)", text.strip()) if isinstance(text, str) else None
    if not m:
        raise AspectError(f"an aspect looks like 9:16 or 16:9 (width:height, whole numbers 1-99), got {text!r}")
    w, h = int(m[1]), int(m[2])
    g = math.gcd(w, h)
    w, h = w // g, h // g
    if not MIN_RATIO <= w / h <= MAX_RATIO:
        raise AspectError(f"aspect {w}:{h} is too extreme (width/height must be between 1:3 and 3:1)")
    return w, h


def check_aspect(text: str) -> str:
    w, h = parse_aspect(text)
    return f"{w}:{h}"


Aspect = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]?:[1-9][0-9]?$"), AfterValidator(check_aspect)]


def slug(aspect: str) -> str:
    """'16:9' -> '16x9' (folder and file names)."""
    return aspect.replace(":", "x")


def ratio(aspect: str) -> float:
    w, h = parse_aspect(aspect)
    return w / h


def parse_aspects(text: str) -> list[str]:
    """'9:16, 16:9,9:16' -> ['9:16', '16:9'] (order kept, repeats dropped)."""
    out = [check_aspect(p) for p in text.split(",") if p.strip()]
    if not out:
        raise AspectError("give at least one aspect, e.g. 9:16,16:9")
    return list(dict.fromkeys(out))


def derived_size(aspect: str, short_side: int) -> tuple[int, int]:
    """A size for an aspect without a table entry: short side `short_side`, long side even."""
    w, h = parse_aspect(aspect)
    long = max(2, round(short_side * max(w, h) / min(w, h) / 2) * 2)
    return (long, short_side) if w >= h else (short_side, long)


def _parse_size(value):
    if isinstance(value, str):
        m = re.fullmatch(r"(\d+)x(\d+)", value.strip())
        if not m:
            raise ValueError(f"a size looks like 1080x1920, got {value!r}")
        return int(m[1]), int(m[2])
    return value


def _check_size(value: tuple[int, int]) -> tuple[int, int]:
    w, h = value
    for side in (w, h):
        if side % 2 or not MIN_SIDE <= side <= MAX_SIDE:
            raise ValueError(f"size {w}x{h}: each side must be even and {MIN_SIDE}..{MAX_SIDE} px")
    return w, h


Size = Annotated[tuple[int, int], BeforeValidator(_parse_size), AfterValidator(_check_size)]


def check_size_matches(aspect: str, size: tuple[int, int]) -> None:
    w, h = size
    if abs((w / h) / ratio(aspect) - 1) > SIZE_TOLERANCE:
        raise ValueError(f"size {w}x{h} is not {aspect} (ratio {w / h:.4f}, want {ratio(aspect):.4f})")
```

In `editz/compose.py`, replace:

```python
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, camera.clips[cid], cfg.reframe):
```

with:

```python
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, camera.clips[cid], cfg.reframe,
                                                                  (rmeta["width"], rmeta["height"])):
```

In `editz/config.py`, replace:

```python
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parent.parent


class SdkConfig(BaseModel):
```

with:

```python
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, field_validator, model_validator

from editz.aspects import (DEFAULT_ASPECT, DEFAULT_SIZES, Aspect, Size, check_aspect, check_size_matches,
                           derived_size)

REPO_ROOT = Path(__file__).resolve().parent.parent


class SdkConfig(BaseModel):
```

Then replace:

```python
    """One target platform: its UI safe zone (Plan 2c) and its export preset (Plan 2d)."""

    model_config = ConfigDict(extra="forbid")

    safe_zone: SafeZone
    max_duration_s: float = Field(180.0, gt=0, le=3600)  # longest upload the platform treats as short-form
    width: int = Field(1080, ge=16, multiple_of=2)
    height: int = Field(1920, ge=16, multiple_of=2)
```

with:

```python
    """One target platform: the formats it takes, its UI safe zone per format (Plan 2c, Plan 5) and its export
    preset (Plan 2d). The file's size is its format's [output.sizes] entry."""

    model_config = ConfigDict(extra="forbid")

    aspects: Annotated[list[Aspect], Field(min_length=1, max_length=8)] | Literal["any"] = [DEFAULT_ASPECT]
    safe_zone: SafeZone  # at aspects[0], the platform's native format ("any": at every format)
    safe_zones: dict[Aspect, SafeZone] = {}  # at the platform's other formats (aspects[1:])
    max_duration_s: float = Field(180.0, gt=0, le=3600)  # longest upload the platform takes in this preset
```

Then replace:

```python
    filename: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None = None  # default: the name


# Export presets (Plan 2d) keep the spec's defaults (1080x1920, source fps, H.264 High, 12 Mbps, AAC 48 kHz,
# +faststart, -14 LUFS). Duration caps: Reels 3 min (Instagram, Jan 2025), Shorts 3 min (YouTube, Oct 2024),
# TikTok 10 min (Feb 2022). Shorts audio is 384 kbps, YouTube's upload recommendation; the others publish none.
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}, "max_duration_s": 180.0},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}, "max_duration_s": 180.0,
               "audio_kbps": 384},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}, "max_duration_s": 600.0},
}
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Blend = Literal["none", "blend", "mci"]


class ReframeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(1080, ge=16, multiple_of=2)
    height: int = Field(1920, ge=16, multiple_of=2)
    interp: Literal["line", "cubic", "lanczos"] = "cubic"  # v360 interpolation
    angle_step: float = Field(0.05, ge=0.01, le=1.0)  # degrees: camera poses snap to this, so tiny drifts send no
```

with:

```python
    filename: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None = None  # default: the name

    @model_validator(mode="after")
    def _zones(self) -> "PlatformConfig":
        if self.aspects == "any":
            if self.safe_zones:
                raise ValueError('aspects = "any" uses safe_zone for every format; drop safe_zones')
            return self
        if len(set(self.aspects)) != len(self.aspects):
            raise ValueError("aspects must not repeat")
        missing = [a for a in self.aspects[1:] if a not in self.safe_zones]
        extra = [a for a in self.safe_zones if a not in self.aspects[1:]]
        if missing or extra:
            others = ", ".join(self.aspects[1:]) or "none"
            raise ValueError(f"safe_zones must have exactly the formats after the first ({others}); "
                             f"missing: {missing or 'none'}; not in aspects: {extra or 'none'}")
        return self

    def supports(self, aspect: str) -> bool:
        return self.aspects == "any" or aspect in self.aspects

    def native(self, aspect: str) -> bool:
        """The platform's own format: its files keep the plain name (reels.mp4); others get a suffix."""
        return self.aspects != "any" and aspect == self.aspects[0]

    def zone(self, aspect: str) -> SafeZone:
        if not self.supports(aspect):
            raise ValueError(f"this platform takes {', '.join(self.aspects)}, not {aspect}")
        if self.aspects == "any" or aspect == self.aspects[0]:
            return self.safe_zone
        return self.safe_zones[aspect]


# Export presets (Plan 2d) keep the spec's defaults (source fps, H.264 High, 12 Mbps, AAC 48 kHz, +faststart,
# -14 LUFS). Duration caps: Reels 3 min (Instagram, Jan 2025), Shorts 3 min (YouTube, Oct 2024), TikTok 10 min
# (Feb 2022). Shorts audio is 384 kbps, YouTube's upload recommendation; the others publish none.
# Plan 5 adds three platform-neutral presets (checked 2026-10-19):
# - youtube (16:9): YouTube's recommended upload settings (support.google.com/youtube/answer/1722171: H.264 High,
#   closed GOP of half the frame rate, 2 B-frames, 1080p SDR 8 Mbps at 24-30 fps / 12 Mbps at 48-60, AAC-LC
#   384 kbps stereo 48 kHz, moov first); 15 min, the default limit for unverified accounts (answer/71673).
# - feed (4:5, 1:1): feed posts (Instagram, Facebook, LinkedIn, X); 1080x1350 / 1080x1080. 140 s, X's limit for
#   accounts without Premium (third-party guides; help.x.com refused automated reads), the shortest of these.
# - master (any format): a generic upload master; 60 min.
# Safe zones outside 9:16 are ESTIMATES, built from SMPTE ST 2046-1's safe title area (90% of width and height,
# i.e. 5% margins): youtube adds 7% at the bottom for the player's progress bar and controls; feed 4:5 adds 3%
# left and right for the profile grid's 3:4 crop (Instagram, Jan 2025); 1:1 and master use the 5% margins.
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}, "max_duration_s": 180.0},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}, "max_duration_s": 180.0,
               "audio_kbps": 384},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}, "max_duration_s": 600.0},
    "youtube": {"aspects": ["16:9"], "safe_zone": {"top": 0.05, "bottom": 0.12, "left": 0.05, "right": 0.05},
                "max_duration_s": 900.0, "audio_kbps": 384},
    "feed": {"aspects": ["4:5", "1:1"], "safe_zone": {"top": 0.05, "bottom": 0.05, "left": 0.08, "right": 0.08},
             "safe_zones": {"1:1": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05}},
             "max_duration_s": 140.0},
    "master": {"aspects": "any", "safe_zone": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05},
               "max_duration_s": 3600.0},
}
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Blend = Literal["none", "blend", "mci"]


class OutputConfig(BaseModel):
    """Output formats (Plan 5): the default for new plans, and each format's frame size."""

    model_config = ConfigDict(extra="forbid")

    default_aspect: Aspect = DEFAULT_ASPECT  # what `editz run` plans for without --aspects (a plan file says its own)
    short_side: int = Field(1080, ge=64, le=4096, multiple_of=2)  # formats without a sizes entry: this short side
    sizes: dict[Aspect, Size] = Field(default_factory=dict, validate_default=True)  # "16:9" = "1920x1080"

    @field_validator("sizes", mode="before")
    @classmethod
    def _merge_sizes(cls, value):
        """[output.sizes] "16:9" = "1280x720" changes that format only; the others keep their defaults."""
        if not isinstance(value, dict):
            return value
        given: dict = {}
        for key, size in value.items():
            name = check_aspect(key)
            if name in given:
                raise ValueError(f"[output.sizes] gives {name} twice ({key!r} is {name})")
            given[name] = size
        return {**DEFAULT_SIZES, **given}

    @model_validator(mode="after")
    def _sizes_match(self) -> "OutputConfig":
        for aspect, size in self.sizes.items():
            check_size_matches(aspect, size)
        return self

    def size(self, aspect: str) -> tuple[int, int]:
        return self.sizes.get(aspect) or derived_size(aspect, self.short_side)


class ReframeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interp: Literal["line", "cubic", "lanczos"] = "cubic"  # v360 interpolation
    angle_step: float = Field(0.05, ge=0.01, le=1.0)  # degrees: camera poses snap to this, so tiny drifts send no
```

Then replace:

```python
    text: TextConfig = TextConfig()
    reframe: ReframeConfig = ReframeConfig()
```

with:

```python
    text: TextConfig = TextConfig()
    output: OutputConfig = OutputConfig()
    reframe: ReframeConfig = ReframeConfig()
```

Then replace:

```python
    @field_validator("platforms", mode="before")
    @classmethod
    def _merge_platform_defaults(cls, value):
        """[platforms.reels.safe_zone] top = 0.1 changes only that key; other platforms keep their defaults."""
        if not isinstance(value, dict):
            return value
        merged = {name: {**p, "safe_zone": dict(p["safe_zone"])} for name, p in DEFAULT_PLATFORMS.items()}
```

with:

```python
    @model_validator(mode="before")
    @classmethod
    def _moved_sizes(cls, data):
        """Frame sizes moved to [output.sizes] in Plan 5: say so instead of 'extra inputs are not permitted'."""
        if not isinstance(data, dict):
            return data
        tables = [("[reframe]", data.get("reframe"))] + [(f"[platforms.{n}]", p) for n, p in
                                                          (data.get("platforms") or {}).items()]
        for where, table in tables:
            if isinstance(table, dict) and ({"width", "height"} & set(table)):
                raise ValueError(f"{where} width/height moved to [output.sizes] (one size per format, e.g. "
                                 '"9:16" = "1080x1920"); an export\'s size is its format\'s size')
        return data

    @field_validator("platforms", mode="before")
    @classmethod
    def _merge_platform_defaults(cls, value):
        """[platforms.reels.safe_zone] top = 0.1 changes only that key; other platforms keep their defaults."""
        if not isinstance(value, dict):
            return value
        merged = {name: {**p, "safe_zone": dict(p["safe_zone"]),
                         "safe_zones": {a: dict(z) for a, z in p.get("safe_zones", {}).items()}}
                  for name, p in DEFAULT_PLATFORMS.items()}
```

Then replace:

```python
            merged[name] = {**base, **p, "safe_zone": zone}
```

with:

```python
            zones = {a: dict(z) for a, z in base.get("safe_zones", {}).items()}
            for a, z in (p.get("safe_zones") or {}).items():
                zones[a] = {**zones.get(a, {}), **(z.model_dump() if isinstance(z, SafeZone) else z)}
            if "aspects" in p:  # a platform's own format list drops the default zones of formats it no longer has
                keep = p["aspects"][1:] if isinstance(p["aspects"], list) else []
                zones = {a: z for a, z in zones.items() if a in keep}
            merged[name] = {**base, **p, "safe_zone": zone, "safe_zones": zones}
```

In `editz/export.py`, replace:

```python
from editz import generations
from editz.audio import AudioError, loudness, renormalise
```

with:

```python
from editz import generations
from editz.aspects import DEFAULT_ASPECT
from editz.audio import AudioError, loudness, renormalise
```

Then replace:

```python
def video_filter(size: tuple[int, int], fps: int | Fraction, p: PlatformConfig) -> str:
    return chain(f"scale={p.width}:{p.height}:flags=lanczos,setsar=1" if size != (p.width, p.height) else "",
                 f"fps={fps_str(out_fps(p, fps))}" if Fraction(fps) != out_fps(p, fps) else "", "format=yuv420p")


def export_cmd(draft: Path, out: Path, p: PlatformConfig, size: tuple[int, int], fps: int | Fraction,
               audio: Path | None) -> list[str]:
    inputs = ["-i", str(draft)] + (["-i", str(audio)] if audio else [])
    amap = "1:a:0" if audio else "0:a:0"
    return ffmpeg_argv(*inputs, "-map", "0:v:0", "-map", amap, "-vf", video_filter(size, fps, p), *video_args(p, out_fps(p, fps)),
```

with:

```python
def video_filter(size: tuple[int, int], fps: int | Fraction, p: PlatformConfig, target: tuple[int, int]) -> str:
    """Scale only when the draft isn't already the output size (its format's [output.sizes] entry)."""
    return chain(f"scale={target[0]}:{target[1]}:flags=lanczos,setsar=1" if tuple(size) != tuple(target) else "",
                 f"fps={fps_str(out_fps(p, fps))}" if Fraction(fps) != out_fps(p, fps) else "", "format=yuv420p")


def export_cmd(draft: Path, out: Path, p: PlatformConfig, size: tuple[int, int], fps: int | Fraction,
               audio: Path | None, target: tuple[int, int]) -> list[str]:
    inputs = ["-i", str(draft)] + (["-i", str(audio)] if audio else [])
    amap = "1:a:0" if audio else "0:a:0"
    return ffmpeg_argv(*inputs, "-map", "0:v:0", "-map", amap, "-vf", video_filter(size, fps, p, target), *video_args(p, out_fps(p, fps)),
```

Then replace:

```python
def check(path: Path, p: PlatformConfig, duration_s: float, silent: bool, fps: int | Fraction,
          run: BytesRunner = run_bytes) -> dict:
```

with:

```python
def check(path: Path, p: PlatformConfig, target: tuple[int, int], duration_s: float, silent: bool,
          fps: int | Fraction, run: BytesRunner = run_bytes) -> dict:
```

Then replace:

```python
        "size": ((v.get("width"), v.get("height")) == (p.width, p.height), f"{v.get('width')}x{v.get('height')}"),
```

with:

```python
        "size": ((v.get("width"), v.get("height")) == tuple(target), f"{v.get('width')}x{v.get('height')}"),
```

Then replace:

```python
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "presets": presets,
                       "music": [report["music"]["track_id"], report["music"]["start_s"]]}, sort_keys=True)
```

with:

```python
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "presets": presets,
                       "size": list(cfg.output.size(DEFAULT_ASPECT)),
                       "music": [report["music"]["track_id"], report["music"]["start_s"]]}, sort_keys=True)
```

Then replace:

```python
        size, fps = tuple(report["size"]), exact_fps(report["fps_exact"])
        target = report["music"]["target_lufs"]
```

with:

```python
        size, fps = tuple(report["size"]), exact_fps(report["fps_exact"])
        out_size = cfg.output.size(DEFAULT_ASPECT)
        target = report["music"]["target_lufs"]
```

Then replace:

```python
                render_to(file, lambda t: export_cmd(draft, t, p, size, fps, audio), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {n} failed: {e}") from e
            if audio:
                audio.unlink()
            checks = {"file": check(file, p, duration, False, fps, run), "silent": check(silent, p, duration, True, fps, run)}
```

with:

```python
                render_to(file, lambda t: export_cmd(draft, t, p, size, fps, audio, out_size), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {n} failed: {e}") from e
            if audio:
                audio.unlink()
            checks = {"file": check(file, p, out_size, duration, False, fps, run),
                      "silent": check(silent, p, out_size, duration, True, fps, run)}
```

In `editz/reframe.py`, replace:

```python
from editz import generations
from editz.camera import poses_for, sendcmd_script, v360_filter
```

with:

```python
from editz import generations
from editz.aspects import DEFAULT_ASPECT
from editz.camera import poses_for, sendcmd_script, v360_filter
```

Then replace:

```python
def fingerprint(inp: ClipInput, path: CameraPath, cfg: ReframeConfig) -> str:
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1], "rate": fps_str(inp.rate),
               "path": path.model_dump(mode="json"), "cfg": cfg.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def reframe_cmd(inp: ClipInput, first_pose, cfg: ReframeConfig, out: Path, script: Path | None,
                links: Path | None) -> list[str]:
```

with:

```python
def fingerprint(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, size: tuple[int, int]) -> str:
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1], "rate": fps_str(inp.rate),
               "path": path.model_dump(mode="json"), "cfg": cfg.model_dump(mode="json"), "size": list(size)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def reframe_cmd(inp: ClipInput, first_pose, cfg: ReframeConfig, size: tuple[int, int], out: Path,
                script: Path | None, links: Path | None) -> list[str]:
```

Then replace:

```python
               v360_filter(first_pose, cfg.width, cfg.height, cfg.interp), "scale=out_range=tv", "format=yuv420p")
    return ffmpeg_argv(*source, "-vf", vf, "-frames:v", str(inp.frames), "-an", "-c:v", "libx264",
                       "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p", "-color_range", "tv",
                       "-f", "mp4", str(out))


def render_clip(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, out: Path, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None) -> int:
    """Render one clip to `out` (atomically); returns the number of sendcmd lines."""
    poses = poses_for(path, frame_times(inp), float(inp.rate), cfg.angle_step)
    script_text = sendcmd_script(poses, float(inp.rate), cfg.width, cfg.height)
```

with:

```python
               v360_filter(first_pose, *size, cfg.interp), "scale=out_range=tv", "format=yuv420p")
    return ffmpeg_argv(*source, "-vf", vf, "-frames:v", str(inp.frames), "-an", "-c:v", "libx264",
                       "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p", "-color_range", "tv",
                       "-f", "mp4", str(out))


def render_clip(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, size: tuple[int, int], out: Path,
                run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None) -> int:
    """Render one clip at `size` to `out` (atomically); returns the number of sendcmd lines."""
    poses = poses_for(path, frame_times(inp), float(inp.rate), cfg.angle_step)
    script_text = sendcmd_script(poses, float(inp.rate), *size)
```

Then replace:

```python
            render_to(out, lambda t: reframe_cmd(inp, poses[0], cfg, t, script, links), run, timeout=TIMEOUT)
```

with:

```python
            render_to(out, lambda t: reframe_cmd(inp, poses[0], cfg, size, t, script, links), run, timeout=TIMEOUT)
```

Then replace:

```python
    prints = {i.clip.id: fingerprint(i, camera.clips[i.clip.id], cfg.reframe) for i in inputs}
```

with:

```python
    size = cfg.output.size(DEFAULT_ASPECT)
    prints = {i.clip.id: fingerprint(i, camera.clips[i.clip.id], cfg.reframe, size) for i in inputs}
```

Then replace:

```python
                commands, reused = render_clip(inp, camera.clips[cid], cfg.reframe, out, run, count), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "width": cfg.reframe.width,
                                       "height": cfg.reframe.height, "clips": meta})
```

with:

```python
                commands, reused = render_clip(inp, camera.clips[cid], cfg.reframe, size, out, run, count), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "width": size[0],
                                       "height": size[1], "clips": meta})
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_aspects.py tests/test_config_2c.py tests/test_config_2d.py tests/test_platforms.py tests/test_reframe.py tests/test_export.py tests/test_cli_reel.py -q`

Expected: PASS (`63 passed`)

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q`

Expected: PASS (`909 passed, 18 skipped`)

- [ ] **Step 7: Commit**

```bash
git add editz/aspects.py editz/compose.py editz/config.py editz/export.py editz/reframe.py tests/agentfix.py tests/test_aspects.py tests/test_cli_reel.py tests/test_compose.py tests/test_config_2c.py tests/test_config_2d.py tests/test_export.py tests/test_platforms.py tests/test_reel_sample.py tests/test_reframe.py
git commit -m "feat: output formats in config: aspects, [output] sizes, per-format platform zones, youtube/feed/master presets"
```

---

### Task 2: Select platforms per output format

**Files:**
- Modify: `editz/platforms.py`
- Modify: `tests/test_platforms.py` (test)

- [ ] **Step 1: Decisions**

- `select_outputs(cfg, aspects, platforms=None, platform=None) -> {format: [platform, ...]}`. Named platforms
  export each format they take; a named platform that takes none of the formats, or a format no named platform
  takes, is an error that says which platforms do. Without names each format gets `FORMAT_TARGETS` (9:16 →
  reels, shorts, tiktok; 16:9 → youtube; 4:5 and 1:1 → feed), else `master`.
- `shortest_cap()` is the Director's limit across every (format, platform); `output_key()`/`output_stem()` name a
  file: the platform's own format keeps the plain name, another format gets the slug (`feed-1x1`).
- `safe_zone_for(cfg, names, aspect="9:16")` intersects the zones at one format; `select_platforms` is unchanged.

- [ ] **Step 2: Write the failing tests**

In `tests/test_platforms.py`, replace:

```python
from editz.platforms import PlatformError, intersect, safe_rect, safe_zone_for, select_platforms
```

with:

```python
from editz.platforms import (PlatformError, intersect, output_key, output_stem, safe_rect, safe_zone_for,
                             select_outputs, select_platforms, shortest_cap)
```

Then replace:

```python
        intersect([])
```

with:

```python
        intersect([])


def test_outputs_per_format_by_default():
    cfg = Config()
    assert select_outputs(cfg, ["9:16"]) == {"9:16": ["reels", "shorts", "tiktok"]}
    assert select_outputs(cfg, ["9:16", "16:9", "4:5", "1:1", "4:3"]) == {
        "9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"], "1:1": ["feed"],
        "4:3": ["master"]}
    assert shortest_cap(cfg, select_outputs(cfg, ["9:16", "4:5"])) == 140.0


def test_named_platforms_must_fit_the_formats():
    cfg = Config()
    assert select_outputs(cfg, ["9:16", "16:9"], platforms="reels,youtube,master") == {
        "9:16": ["reels", "master"], "16:9": ["youtube", "master"]}
    with pytest.raises(PlatformError, match=r"shorts takes 9:16: none of the formats 16:9"):
        select_outputs(cfg, ["16:9"], platforms="youtube,shorts")
    with pytest.raises(PlatformError, match=r"no selected platform takes 4:5 \(these do: feed, master\)"):
        select_outputs(cfg, ["9:16", "4:5"], platform="reels")
    with pytest.raises(PlatformError, match="no output formats"):
        select_outputs(cfg, [])


def test_zones_names_and_files_per_format():
    cfg = Config(platforms={"feed": {"filename": "post"}})
    assert safe_zone_for(cfg, ["youtube", "master"], "16:9") == SafeZone(top=0.05, bottom=0.12, left=0.05, right=0.05)
    assert safe_zone_for(cfg, ["feed"], "1:1").left == 0.05
    with pytest.raises(PlatformError, match="takes 9:16, not 4:5"):
        safe_zone_for(cfg, ["reels"], "4:5")
    assert [output_key(cfg, n, a) for n, a in (("reels", "9:16"), ("feed", "4:5"), ("feed", "1:1"),
                                               ("master", "4:3"))] == ["reels", "feed", "feed-1x1", "master-4x3"]
    assert [output_stem(cfg, "feed", a) for a in ("4:5", "1:1")] == ["post", "post-1x1"]
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_platforms.py -q`

Expected: FAIL (`ImportError: cannot import name 'output_key' from 'editz.platforms'`)

- [ ] **Step 4: Implement**

In `editz/platforms.py`, replace:

```python
"""Target platforms and their safe zones ([platforms.<name>.safe_zone] in config.toml).

By default text must fit every selected platform at once, so the usable area is the intersection of their
safe areas: the largest margin on each side. `--platform <name>` uses just that platform's zone.
"""
from dataclasses import dataclass

from editz.config import Config, SafeZone

DEFAULT_TARGETS = ("reels", "shorts", "tiktok")
```

with:

```python
"""Target platforms, the formats they take, and their safe zones ([platforms.<name>] in config.toml).

By default text must fit every selected platform at once, so the usable area is the intersection of their
safe areas: the largest margin on each side. `--platform <name>` uses just that platform's zone.

Plan 5: a platform takes one or more formats (`aspects`), with a safe zone per format. One edit can be exported
in several formats; select_outputs() says which platforms export each one, and every zone, cap and file name
is per (platform, format). A platform's own (first) format keeps the plain file name (reels.mp4); another
format gets the slug (feed-1x1.mp4).
"""
from dataclasses import dataclass

from editz.aspects import DEFAULT_ASPECT, slug
from editz.config import Config, SafeZone

DEFAULT_TARGETS = ("reels", "shorts", "tiktok")
# What each format is exported for when no platform is named: its own platforms, else the generic master.
FORMAT_TARGETS: dict[str, tuple[str, ...]] = {"9:16": DEFAULT_TARGETS, "16:9": ("youtube",), "4:5": ("feed",),
                                              "1:1": ("feed",)}
FALLBACK = "master"
```

Then replace:

```python
    return list(dict.fromkeys(names))


def intersect(zones: list[SafeZone]) -> SafeZone:
    if not zones:
        raise PlatformError("no safe zones to intersect")
```

with:

```python
    return list(dict.fromkeys(names))


def takes(cfg: Config, name: str) -> str:
    a = cfg.platforms[name].aspects
    return "any format" if a == "any" else ", ".join(a)


def select_outputs(cfg: Config, aspects: list[str], platforms: str | None = None,
                   platform: str | None = None) -> dict[str, list[str]]:
    """{format: [platform, ...]} for every format. Named platforms export each format they take; every named
    platform must take one of the formats and every format must have a platform (e.g. shorts is 9:16 only).
    Without names: each format's FORMAT_TARGETS (those configured), else `master`."""
    if not aspects:
        raise PlatformError("no output formats")
    if platform or platforms:
        names = select_platforms(cfg, platforms=platforms, platform=platform)
        out = {a: [n for n in names if cfg.platforms[n].supports(a)] for a in aspects}
        idle = [n for n in names if not any(n in v for v in out.values())]
        if idle:
            raise PlatformError(f"{'; '.join(f'{n} takes {takes(cfg, n)}' for n in idle)}: none of the formats "
                                f"{', '.join(aspects)} (drop it, or add a format it takes)")
    else:
        out = {}
        for a in aspects:
            own = [n for n in FORMAT_TARGETS.get(a, ()) if n in cfg.platforms and cfg.platforms[n].supports(a)]
            fallback = [FALLBACK] if FALLBACK in cfg.platforms and cfg.platforms[FALLBACK].supports(a) else []
            out[a] = own or fallback
    bare = [a for a, v in out.items() if not v]
    if bare:
        hint = {a: [n for n in sorted(cfg.platforms) if cfg.platforms[n].supports(a)] for a in bare}
        raise PlatformError("no selected platform takes " + "; ".join(
            f"{a} (these do: {', '.join(h) or 'none configured'})" for a, h in hint.items()))
    return out


def shortest_cap(cfg: Config, outputs: dict[str, list[str]]) -> float:
    """The shortest duration cap of every selected (format, platform)."""
    return min(cfg.platforms[n].max_duration_s for names in outputs.values() for n in names)


def output_key(cfg: Config, name: str, aspect: str) -> str:
    """export.json's key for (platform, format): 'reels' (its own format), 'feed-1x1', 'master-4x3'."""
    return name if cfg.platforms[name].native(aspect) else f"{name}-{slug(aspect)}"


def output_stem(cfg: Config, name: str, aspect: str) -> str:
    """The file name stem: the preset's filename (default: the platform), plus the slug off its own format."""
    stem = cfg.platforms[name].filename or name
    return stem if cfg.platforms[name].native(aspect) else f"{stem}-{slug(aspect)}"


def intersect(zones: list[SafeZone]) -> SafeZone:
    if not zones:
        raise PlatformError("no safe zones to intersect")
```

Then replace:

```python
def safe_zone_for(cfg: Config, names: list[str]) -> SafeZone:
    return intersect([cfg.platforms[n].safe_zone for n in names])
```

with:

```python
def safe_zone_for(cfg: Config, names: list[str], aspect: str = DEFAULT_ASPECT) -> SafeZone:
    """The intersection of these platforms' safe zones at one format."""
    try:
        return intersect([cfg.platforms[n].zone(aspect) for n in names])
    except ValueError as e:
        raise PlatformError(str(e)) from e
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_platforms.py -q`

Expected: PASS (`6 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/platforms.py tests/test_platforms.py
git commit -m "feat: select platforms per output format; per-format zones, caps and file names"
```

---

### Task 3: Plan `aspect`/`formats`, camera `overrides`, cue `placements` (schema v1, additive)

**Files:**
- Modify: `editz/edit.py`
- Create: `tests/test_edit_formats.py` (test)

- [ ] **Step 1: Decisions**

- `ReelPlan.aspect: Aspect = "9:16"`, `ReelPlan.formats: list[Aspect]` (≤ 5, no repeats, not the aspect);
  `outputs()` = `[aspect, *formats]`; `placed_in(cue, aspect)` reads `placed` (the plan's own format) or
  `placements[aspect]`.
- `CameraPath.overrides: {aspect: [Keyframe, ...]}`: keyframes for one format instead of the shared ones, same
  rules (strictly increasing times, checked per override).
- `TextCue.placements: {aspect: Placed}`: compose's auto placement in each extra format.
- `version` stays `Literal[1]` (decision 2). The back-compat test loads a v1 plan without the new keys and
  checks it means 9:16 only.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_edit_formats.py`:

```python
"""Plan 5's additions to plan.json / camera.json: optional, so every existing v1 file keeps its meaning."""
import json
from pathlib import Path

import pytest
from test_edit import camera_json, plan_json

from editz.edit import CameraFile, EditError, ReelPlan, load_camera, load_plan, save_model, schema

PLACED = {"x": 0.5, "y": 0.8, "align": "center", "cost": 0.1, "basis": "0" * 16}


def test_a_v1_plan_without_formats_is_9x16_only(tmp_path: Path):
    """The back-compat contract: a plan written before Plan 5 loads, means 9:16 only, and saves unchanged."""
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_json()))
    plan = load_plan(path)
    assert (plan.version, plan.aspect, plan.formats, plan.outputs()) == (1, "9:16", [], ["9:16"])
    assert plan.cues[0].placements == {} and plan.placed_in(plan.cues[0], "9:16") is None
    camera = CameraFile.model_validate_json(json.dumps(camera_json()))
    assert camera.clips["c1"].overrides == {}


def test_formats_and_placements_roundtrip(tmp_path: Path):
    cues = plan_json()["cues"]
    cues[0] = {**cues[0], "placed": PLACED, "placements": {"16:9": {**PLACED, "y": 0.7}}}
    plan = ReelPlan.model_validate_json(json.dumps(plan_json(aspect="9:16", formats=["16:9", "32:40"], cues=cues)))
    assert plan.outputs() == ["9:16", "16:9", "4:5"]  # stored in lowest terms
    assert plan.placed_in(plan.cues[0], "9:16").y == 0.8 and plan.placed_in(plan.cues[0], "16:9").y == 0.7
    assert plan.placed_in(plan.cues[0], "4:5") is None
    save_model(tmp_path / "p.json", plan)
    assert load_plan(tmp_path / "p.json") == plan
    landscape = ReelPlan.model_validate_json(json.dumps(plan_json(aspect="16:9")))
    assert landscape.outputs() == ["16:9"]


@pytest.mark.parametrize("over", [{"formats": ["16:9", "16:9"]}, {"formats": ["9:16"]}, {"aspect": "16x9"},
                                  {"aspect": "5:1"}, {"formats": ["1:1", "4:5", "4:3", "16:9", "2:3", "3:2"]}])
def test_bad_formats_are_rejected(tmp_path: Path, over):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_json(**over)))
    with pytest.raises(EditError):
        load_plan(path)


def test_camera_overrides_per_format(tmp_path: Path):
    kfs = [{"t": 1.0, "yaw": -10.0, "pitch": 0.0}, {"t": 3.0, "yaw": 10.0, "pitch": 0.0}]
    camera = CameraFile.model_validate_json(json.dumps(camera_json(overrides={"16:9": kfs})))
    assert [k.yaw for k in camera.clips["c1"].overrides["16:9"]] == [-10.0, 10.0]
    path = tmp_path / "camera.json"
    path.write_text(json.dumps(camera_json(overrides={"16:9": kfs[::-1]})))
    with pytest.raises(EditError, match="overrides 16:9: keyframe times must be strictly increasing"):
        load_camera(path)


def test_schema_shows_the_new_fields():
    plan = schema("plan")
    assert plan["properties"]["aspect"]["default"] == "9:16" and plan["properties"]["version"]["const"] == 1
    assert "overrides" in schema("camera")["$defs"]["CameraPath"]["properties"]
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_edit_formats.py tests/test_edit.py -q`

Expected: FAIL (`AttributeError: 'ReelPlan' object has no attribute 'aspect'`)

- [ ] **Step 4: Implement**

In `editz/edit.py`, replace:

```python
- files are always parsed as JSON text (model_validate_json), so arrays become tuples where a field is a tuple;
- `version` is a literal, bumped on any breaking change; `editz schema plan|camera` prints the JSON Schema.

Times: clip in/out, speed segments and camera keyframes are SOURCE seconds (Plan 2b's contract); text cues and
```

with:

```python
- files are always parsed as JSON text (model_validate_json), so arrays become tuples where a field is a tuple;
- `version` is a literal, bumped on any breaking change; `editz schema plan|camera` prints the JSON Schema.

Output formats (Plan 5) are additive and optional, so `version` stays 1: a plan without `aspect` is 9:16 only,
exactly as before. `aspect` is the format the edit is composed for, `formats` the extra ones made from the same
edit; a camera path may give `overrides` (other keyframes) for one format, and a cue's auto placement in each
extra format is kept in `placements`. An older editz refuses these keys (extra="forbid"): never a silent misread.

Times: clip in/out, speed segments and camera keyframes are SOURCE seconds (Plan 2b's contract); text cues and
```

Then replace:

```python
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from editz.fsutil import write_json

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

# Caps on what an agent-written file may hold (a runaway agent must not be able to make compose crawl).
```

with:

```python
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from editz.aspects import DEFAULT_ASPECT, Aspect
from editz.fsutil import write_json

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

# Caps on what an agent-written file may hold (a runaway agent must not be able to make compose crawl).
```

Then replace:

```python
MAX_FRAME = 10**9
# Text length caps per role (characters); constants so a project can change them in one place.
```

with:

```python
MAX_FRAME = 10**9
MAX_FORMATS = 5  # extra output formats per plan
# Text length caps per role (characters); constants so a project can change them in one place.
```

Then replace:

```python
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0  # HORIZONTAL field of view of the 9:16 frame, degrees
```

with:

```python
    # HORIZONTAL field of view of a 9:16 frame, degrees, in every format: other formats keep that frame's vertical
    # field of view (editz.camera.lens), so a subject is the same height in the frame whatever the format
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0
```

Then replace:

```python
    track: str | None = None  # tracks/<source>/stitched-....json: subjects caption placement keeps clear of
    subjects: Annotated[list[Annotated[int, Field(ge=0, le=MAX_FRAME)]], Field(max_length=MAX_SUBJECTS)] | None = None  # track ids to keep clear of (default: every track in the file)

    @field_validator("space", mode="before")
```

with:

```python
    track: str | None = None  # tracks/<source>/stitched-....json: subjects caption placement keeps clear of
    subjects: Annotated[list[Annotated[int, Field(ge=0, le=MAX_FRAME)]], Field(max_length=MAX_SUBJECTS)] | None = None  # track ids to keep clear of (default: every track in the file)
    # keyframes for one output format instead of `keyframes` (e.g. a 16:9 shot holding two riders); same rules
    overrides: Annotated[dict[Aspect, Annotated[list[Keyframe], Field(min_length=1, max_length=MAX_KEYFRAMES)]],
                         Field(max_length=MAX_FORMATS + 1)] = {}

    @field_validator("space", mode="before")
```

Then replace:

```python
        times = [k.t for k in self.keyframes]
        if any(b <= a for a, b in zip(times, times[1:])):
            raise ValueError("keyframe times must be strictly increasing")
```

with:

```python
        for name, kfs in [("keyframes", self.keyframes)] + [(f"overrides {a}", k) for a, k in self.overrides.items()]:
            times = [k.t for k in kfs]
            if any(b <= a for a, b in zip(times, times[1:])):
                raise ValueError(f"{name}: keyframe times must be strictly increasing")
```

Then replace:

```python
    placed: Placed | None = None
```

with:

```python
    placed: Placed | None = None  # in the plan's `aspect`
    placements: Annotated[dict[Aspect, Placed], Field(max_length=MAX_FORMATS)] = {}  # in its extra `formats`
```

Then replace:

```python
    platform: PlatformName | None = None  # optimise for one platform (its safe zone and cap)
    notes: Annotated[str, Field(max_length=2000)] = ""
```

with:

```python
    platform: PlatformName | None = None  # optimise for one platform (its safe zone and cap)
    aspect: Aspect = DEFAULT_ASPECT  # the output format the edit is composed for (Plan 5)
    formats: Annotated[list[Aspect], Field(max_length=MAX_FORMATS)] = []  # more formats from the same edit
    notes: Annotated[str, Field(max_length=2000)] = ""
```

Then replace:

```python
        if self.platforms and self.platform:
            raise ValueError("give platforms or platform, not both")
        return self

    def style_for(self, cue: TextCue) -> CueStyle:
```

with:

```python
        if self.platforms and self.platform:
            raise ValueError("give platforms or platform, not both")
        if len(set(self.formats)) != len(self.formats) or self.aspect in self.formats:
            raise ValueError("formats must not repeat (and must not repeat aspect)")
        return self

    def outputs(self) -> list[str]:
        """Every format this plan is made in: aspect first."""
        return [self.aspect, *self.formats]

    def placed_in(self, cue: TextCue, aspect: str) -> Placed | None:
        return cue.placed if aspect == self.aspect else cue.placements.get(aspect)

    def style_for(self, cue: TextCue) -> CueStyle:
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_edit_formats.py tests/test_edit.py -q`

Expected: PASS (`63 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/edit.py tests/test_edit_formats.py
git commit -m "feat: plan aspect and formats, per-format camera overrides and cue placements (schema v1, additive)"
```

---

### Task 4: Camera lens per output format

**Files:**
- Modify: `editz/camera.py`
- Create: `tests/test_camera_formats.py` (test)

- [ ] **Step 1: Decisions**

- `lens(fov, w, h) -> Lens(h_fov, v_fov, d_fov, capped)`: keep the vertical field of a 9:16 frame `fov` degrees
  wide; `h_fov = 2·atan(tan(v/2)·w/h)`, capped at `MAX_H_FOV = 120` (then both fields shrink, keeping the aspect).
  A 9:16 frame takes exactly the old formulas (`_is_9x16`), so its filter strings and sendcmd scripts are
  byte-identical to `main`'s (golden values printed by the old code are pinned in the test).
- `d_fov()` and `frame_point()` go through `lens()`; `path_for(path, aspect)` returns the format's override
  keyframes when it has some; `capped_frames()` counts capped poses.
- The ffmpeg tests render a test pattern per format with editz's single `d_fov` and with explicit
  `h_fov`/`v_fov`, and markers at off-centre angles (two subjects near the edges) to check the projection.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_camera_formats.py`:

```python
"""Plan 5: one camera path, every output format (editz.camera.lens)."""
import hashlib
import json
import subprocess

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.camera import MAX_H_FOV, Pose, capped_frames, frame_point, lens, path_for, poses_for, sendcmd_script, v360_filter
from editz.edit import CameraPath
from editz.views import angles_to_equirect

SID = "VID_20261012_101500_007"
PAN = {"space": "stitched", "source": SID, "smoothing_s": 0.25,
       "keyframes": [{"t": 0, "yaw": -30, "pitch": 5, "fov": 75, "ease": "ease"},
                     {"t": 1.0, "yaw": 40, "pitch": -10, "fov": 60}]}


def test_9x16_is_byte_identical_to_before_plan_5():
    """Golden values printed by the pre-Plan-5 code (main @ 2afb502) for this path at 216x384."""
    poses = poses_for(CameraPath.model_validate_json(json.dumps(PAN)), [k / 10 for k in range(12)], 10.0, 0.05)
    assert v360_filter(poses[0], 216, 384, "line") == (
        "v360@cam=e:flat:yaw=-18.75:pitch=2.6:roll=0:d_fov=112.5609:w=216:h=384:reset_rot=1:interp=line")
    script = sendcmd_script(poses, 10.0, 216, 384)
    assert script.splitlines()[3] == "0.350000 v360@cam yaw -0.7, v360@cam pitch -1.3, v360@cam d_fov 108.6924;"
    assert hashlib.sha256(script.encode()).hexdigest() == (
        "3d9d9dd749c628ed5c9a1e9757fd45fbfaf2c2067d5f8e5ce4f855f6f20814f9")
    assert lens(70.0, 1080, 1920).h_fov == 70.0 == lens(70.0, 216, 384).h_fov and not lens(120.0, 1080, 1920).capped


@pytest.mark.parametrize(("size", "h", "v", "capped"), [
    ((1080, 1920), 70.0, 102.4479, False),   # 9:16, the reference
    ((1080, 1350), 89.7618, 102.4479, False),  # 4:5: same vertical field, wider
    ((1080, 1080), 102.4479, 102.4479, False),  # 1:1
    ((1440, 1080), 117.8621, 102.4479, False),  # 4:3: just under the cap
    ((1920, 1080), 120.0, 88.5072, True),      # 16:9: 131 degrees capped to 120, the vertical field narrows
    ((1080, 2160), 63.7968, 102.4479, False),  # 1:2: narrower than 9:16
])
def test_formats_keep_the_vertical_field_of_view(size, h, v, capped):
    got = lens(70.0, *size)
    assert (round(got.h_fov, 4), round(got.v_fov, 4), got.capped) == (h, v, capped)
    assert got.h_fov <= MAX_H_FOV + 1e-9


def test_cap_counts_frames_and_frame_point_follows_the_lens():
    poses = [Pose(0, 0, 40, 0), Pose(0, 0, 60, 0), Pose(0, 0, 70, 0)]
    assert capped_frames(poses, 1920, 1080) == 2 and capped_frames(poses, 1080, 1350) == 0
    # a point 10 degrees right of the centre, at the horizon: same angle, different pixels per format
    for w, h in ((1080, 1920), (1920, 1080), (1080, 1350)):
        u, v = frame_point(Pose(0, 0, 70, 0), w, h, 10.0, 0.0)
        half = np.tan(np.radians(lens(70, w, h).h_fov) / 2)
        assert (u, v) == pytest.approx((w / 2 * (1 + np.tan(np.radians(10)) / half), h / 2))


def test_path_for_uses_a_format_override():
    over = {**PAN, "overrides": {"16:9": [{"t": 0.0, "yaw": 90.0, "pitch": 0.0}]}}
    path = CameraPath.model_validate_json(json.dumps(over))
    assert path_for(path, "16:9").keyframes[0].yaw == 90.0 and path_for(path, "4:5") is path


def _render(vf: str, w: int, h: int, src: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1", "-vf",
                          vf + ",format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w).astype(float)


@needs_ffmpeg
@pytest.mark.parametrize("size", [(384, 216), (216, 270), (216, 216), (288, 216)])
def test_one_d_fov_command_frames_like_explicit_h_and_v(size):
    """v360 derives h_fov/v_fov from d_fov and the output aspect: the d_fov editz sends frames exactly what
    explicit h_fov/v_fov from lens() would (mean difference under 1/255 on a test pattern)."""
    w, h = size
    src = "testsrc2=s=960x480:d=1"
    pose = Pose(20.0, -5.0, 70.0, 0.0)
    got = _render(v360_filter(pose, w, h, "line"), w, h, src)
    ln = lens(pose.fov, w, h)
    want = _render(f"v360=e:flat:yaw=20:pitch=-5:h_fov={ln.h_fov:.4f}:v_fov={ln.v_fov:.4f}:w={w}:h={h}:interp=line",
                   w, h, src)
    assert np.abs(got - want).mean() < 1.0


@needs_ffmpeg
@pytest.mark.parametrize("size", [(216, 384), (384, 216), (216, 270), (216, 216), (288, 216), (192, 384)])
@pytest.mark.parametrize(("yaw", "pitch"), [(25.0, 0.0), (-25.0, 30.0), (0.0, -40.0)])
def test_off_centre_markers_land_where_frame_point_says(size, yaw, pitch):
    """Numerical projection per format, away from the centre (two subjects near the frame edges)."""
    w, h = size
    pose = Pose(0.0, 0.0, 70.0, 0.0)
    expected = frame_point(pose, w, h, yaw, pitch)
    x, y = angles_to_equirect(yaw, pitch, 1440, 720)
    src = f"color=c=black:s=1440x720:d=1,drawbox=x={round(x) - 2}:y={round(y) - 2}:w=4:h=4:c=white:t=fill"
    img = _render(v360_filter(pose, w, h, "line"), w, h, src)
    inside = expected is not None and 3 <= expected[0] <= w - 3 and 3 <= expected[1] <= h - 3
    ys, xs = np.nonzero(img > 60)
    assert bool(len(xs)) == inside, (size, yaw, pitch, expected)
    if inside:
        wts = img[ys, xs]
        centre = ((xs * wts).sum() / wts.sum() + 0.5, (ys * wts).sum() / wts.sum() + 0.5)
        assert centre == pytest.approx(expected, abs=1.5)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_camera_formats.py tests/test_camera.py -q`

Expected: FAIL (`ImportError: cannot import name 'MAX_H_FOV' from 'editz.camera'`)

- [ ] **Step 4: Implement**

In `editz/camera.py`, replace:

```python
  timed (k - 0.5) / fps, half a frame early, so float rounding can never move them to the wrong frame.
- Roll is applied last, in the camera: +roll turns the picture anticlockwise (a point right of centre moves up).

Interpolation between keyframes follows each keyframe's `ease`: "linear"; "hold" (jump at the next keyframe);
```

with:

```python
  timed (k - 0.5) / fps, half a frame early, so float rounding can never move them to the wrong frame.
- Roll is applied last, in the camera: +roll turns the picture anticlockwise (a point right of centre moves up).

Output formats (Plan 5). A keyframe's `fov` is the horizontal field of view of a 9:16 frame. Every other format
keeps that frame's VERTICAL field of view (so a subject is as tall in the frame as in 9:16) and widens or narrows
horizontally with its aspect: h_fov = 2 atan(tan(v_fov / 2) * W / H) (lens()). Wide formats would get very wide
(16:9 at fov 70 -> 131 degrees, stretched at the edges), so h_fov is capped at MAX_H_FOV = 120 degrees, the
widest 9:16 shot a keyframe may ask for; a capped frame keeps its aspect by zooming in (its vertical field
narrows: 16:9 at fov 70 shows 88.5 instead of 102.4 degrees) and is counted and reported. One `d_fov` command
still sets the zoom (v360 derives h_fov and v_fov from it and the output aspect; checked against renders with
explicit h_fov/v_fov). A 9:16 frame takes exactly the pre-Plan-5 formulas, so 9:16 output is unchanged.

Interpolation between keyframes follows each keyframe's `ease`: "linear"; "hold" (jump at the next keyframe);
```

Then replace:

```python
TARGET = "v360@cam"


@dataclass(frozen=True)
class Pose:
    yaw: float
    pitch: float
    fov: float  # horizontal, degrees
    roll: float = 0.0
```

with:

```python
TARGET = "v360@cam"
MAX_H_FOV = 120.0  # degrees: no format looks wider than the widest 9:16 shot (Keyframe.fov's maximum)


@dataclass(frozen=True)
class Lens:
    """What a keyframe fov shows in one frame size: horizontal, vertical and diagonal fields of view."""

    h_fov: float
    v_fov: float
    d_fov: float
    capped: bool  # h_fov hit MAX_H_FOV (the vertical field narrowed to keep the aspect)


def _is_9x16(width: int, height: int) -> bool:
    return width * 16 == height * 9


def lens(fov: float, width: int, height: int) -> Lens:
    """Keep the vertical field of view of a 9:16 frame `fov` degrees wide; cap the horizontal one."""
    if _is_9x16(width, height):  # the reference format: exactly the pre-Plan-5 maths
        half = math.tan(math.radians(fov) / 2)
        v = math.degrees(2 * math.atan(half * height / width))
        d = math.degrees(2 * math.atan(half * math.hypot(1, height / width)))
        return Lens(fov, v, d, False)
    tv = math.tan(math.radians(fov) / 2) * 16 / 9
    th = tv * width / height
    cap = math.tan(math.radians(MAX_H_FOV) / 2)
    capped = th > cap + 1e-12
    if capped:
        th, tv = cap, cap * height / width
    deg = lambda x: math.degrees(2 * math.atan(x))  # noqa: E731
    return Lens(deg(th), deg(tv), deg(math.hypot(th, tv)), capped)


def path_for(path: CameraPath, aspect: str) -> CameraPath:
    """The path one format follows: its `overrides` keyframes when it has some, else the shared ones."""
    kfs = path.overrides.get(aspect)
    return path if kfs is None else path.model_copy(update={"keyframes": kfs})


def capped_frames(poses: Sequence["Pose"], width: int, height: int) -> int:
    return sum(lens(p.fov, width, height).capped for p in poses)


@dataclass(frozen=True)
class Pose:
    yaw: float
    pitch: float
    fov: float  # horizontal, degrees, of a 9:16 frame (lens() gives what another format shows)
    roll: float = 0.0
```

Then replace:

```python
    """The diagonal field of view of a flat view `fov` degrees wide (what v360's d_fov expects)."""
    return math.degrees(2 * math.atan(math.tan(math.radians(fov) / 2) * math.hypot(1, height / width)))
```

with:

```python
    """The diagonal field of view of a width x height frame at keyframe fov `fov` (what v360's d_fov expects)."""
    return lens(fov, width, height).d_fov
```

Then replace:

```python
    p = angles_to_flat(View(pose.yaw, pose.pitch, pose.fov, width, height), yaw, pitch)
```

with:

```python
    p = angles_to_flat(View(pose.yaw, pose.pitch, lens(pose.fov, width, height).h_fov, width, height), yaw, pitch)
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_camera_formats.py tests/test_camera.py -q`

Expected: PASS (`44 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/camera.py tests/test_camera_formats.py
git commit -m "feat: camera lens per output format: keep the 9:16 vertical field of view, cap h_fov at 120"
```

---

### Task 5: Framing check: subjects a shared camera path loses in another format

**Files:**
- Create: `editz/framing.py`
- Create: `tests/test_framing.py` (test)

- [ ] **Step 1: Decisions**

- `lost_subjects(clip, path, tracks, track_fps, times, fps, main, main_size, aspect, size) -> [Lost]`: for each
  tracked subject (stitched space), the frames where its centre is inside the main format's frame but outside
  this format's frame (through each format's own path and lens). Subjects the main format never shows are
  ignored. `Lost.share > LOST_LIMIT (0.1)` is "major"; `message()` tells the Cameraman which override to give.
- Two scenes pin the geometry: 9:16 at fov 70 shows ±35° × ±51°; a rider at yaw 30 stays in every wider format;
  a kite at pitch 47 is lost by 16:9 (its cap leaves ±44°); a subject at yaw 33 is lost by 1:2 (±31.9°) until
  1:2 gets an override.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_framing.py`:

```python
import json

from editz.edit import CameraPath
from editz.framing import LOST_LIMIT, lost_subjects
from editz.track import SubjectTrack, TrackSample

SID = "VID_20261012_101500_007"
TIMES = [k / 10 for k in range(20)]


def path(**over) -> CameraPath:
    data = {"space": "stitched", "source": SID, "smoothing_s": 0.0,
            "keyframes": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}], **over}
    return CameraPath.model_validate_json(json.dumps(data))


def still(tid: int, yaw: float, pitch: float, label: str = "person") -> SubjectTrack:
    return SubjectTrack(id=tid, label=label, score=1.0, samples=[
        TrackSample(t=t, yaw=yaw, pitch=pitch, w_deg=5, h_deg=10, conf=0.9) for t in TIMES])


def test_two_subjects_near_the_edges():
    """9:16 at fov 70 shows yaw +-35 and pitch +-51. A rider at yaw 30 stays in every wider format; a kite at
    pitch 47 is cut by 16:9 (its 120-degree cap leaves pitch +-44) but not by 4:5 or 1:1."""
    tracks = [still(1, 30.0, 0.0), still(2, -5.0, 47.0, "kite")]
    for aspect, size in (("4:5", (1080, 1350)), ("1:1", (1080, 1080)), ("4:3", (1440, 1080))):
        assert lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), aspect, size) == []
    (lost,) = lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "16:9", (1920, 1080))
    assert (lost.track, lost.label, lost.frames, lost.shown, lost.first_t) == (2, "kite", 20, 20, 0.0)
    assert lost.share > LOST_LIMIT and lost.as_dict()["major"]
    assert 'give overrides["16:9"] keyframes' in lost.message()


def test_a_narrower_format_and_an_override_that_fixes_it():
    tracks = [still(1, 33.0, 0.0)]  # inside 9:16's +-35, outside 1:2's +-31.9
    (lost,) = lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "1:2", (1080, 2160))
    assert lost.frames == 20
    fixed = path(overrides={"1:2": [{"t": 0.0, "yaw": 10.0, "pitch": 0.0, "fov": 70.0}]})
    assert lost_subjects("a", fixed, tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "1:2", (1080, 2160)) == []


def test_subjects_the_main_format_never_shows_are_ignored():
    tracks = [still(1, 120.0, 0.0)]  # behind the camera's side in every format
    assert lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "16:9", (1920, 1080)) == []
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_framing.py -q`

Expected: FAIL (`ModuleNotFoundError: No module named 'editz.framing'`)

- [ ] **Step 4: Implement**

Create `editz/framing.py`:

```python
"""Does one camera path frame every output format? (Plan 5)

Formats share the camera path, and every format keeps the main format's vertical field of view, so most framings
carry over. Two cases don't: a format narrower than the main one (1:2 from 9:16; 9:16 from a 16:9 main), and
16:9, whose horizontal field is capped at 120 degrees and so loses some of the vertical field. Then a subject the
main format keeps in frame can fall outside the other format's frame.

lost_subjects() finds that: for each tracked subject (stitched space), the source frames where its centre is
inside the main format's frame but outside this format's frame. editz does not re-centre on its own (that
would change the shot the Cameraman chose): compose reports it (compose.json `framing`), QA turns it into a
Cameraman issue, and the Cameraman's own check refuses a path that loses a subject in a format for more than
LOST_LIMIT of a clip, until it gives that format `overrides` keyframes.
"""
from collections.abc import Sequence
from dataclasses import dataclass

from editz.camera import frame_point, path_for, poses_for
from editz.edit import CameraPath
from editz.placement import _interp
from editz.track import SubjectTrack

LOST_LIMIT = 0.1  # share of a clip's frames (where the main format shows the subject) that counts as a problem


@dataclass(frozen=True)
class Lost:
    clip: str
    aspect: str
    track: int
    label: str
    frames: int  # frames this format loses the subject
    shown: int  # frames the main format shows it
    first_t: float  # source seconds

    @property
    def share(self) -> float:
        return self.frames / self.shown if self.shown else 0.0

    def as_dict(self) -> dict:
        return {"clip": self.clip, "aspect": self.aspect, "track": self.track, "label": self.label,
                "frames": self.frames, "shown": self.shown, "share": round(self.share, 3),
                "first_t": round(self.first_t, 3), "major": self.share > LOST_LIMIT}

    def message(self) -> str:
        return (f"clip {self.clip}: subject #{self.track} ({self.label}) leaves the {self.aspect} frame in "
                f"{self.frames} of {self.shown} frames from {self.first_t:.2f}s (source); give "
                f"overrides[\"{self.aspect}\"] keyframes for this clip")


def _inside(p: tuple[float, float] | None, size: tuple[int, int]) -> bool:
    return p is not None and 0 <= p[0] <= size[0] and 0 <= p[1] <= size[1]


def lost_subjects(clip: str, path: CameraPath, tracks: Sequence[SubjectTrack], track_fps: float,
                  times: Sequence[float], fps: float, main: str, main_size: tuple[int, int], aspect: str,
                  size: tuple[int, int], step: float = 0.05) -> list[Lost]:
    """Subjects shown by format `main` but outside format `aspect`'s frame, per track (only those it loses)."""
    poses_main = poses_for(path_for(path, main), times, fps, step)
    poses = poses_for(path_for(path, aspect), times, fps, step)
    out = []
    for tr in tracks:
        shown = lost = 0
        first = None
        for t, pm, po in zip(times, poses_main, poses):
            at = _interp(tr.samples, t, 1.5 / track_fps)
            if at is None:
                continue
            yaw, pitch = at[0], at[1]
            if not _inside(frame_point(pm, *main_size, yaw, pitch), main_size):
                continue
            shown += 1
            if not _inside(frame_point(po, *size, yaw, pitch), size):
                lost += 1
                first = t if first is None else first
        if lost:
            out.append(Lost(clip, aspect, tr.id, tr.label, lost, shown, first))
    return out
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_framing.py -q`

Expected: PASS (`3 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/framing.py tests/test_framing.py
git commit -m "feat: framing check: subjects a shared camera path loses in another format"
```

---

### Task 6: Reframe every output format, one generation per format

**Files:**
- Modify: `editz/compose.py`
- Modify: `editz/reframe.py`
- Create: `tests/test_reframe_formats.py` (test)

- [ ] **Step 1: Decisions**

- `reframe_base(project, reel, aspect)`: `reels/<n>/reframe` for 9:16 (as before), `reframe-<slug>` otherwise.
  `run_reframe(..., aspect=None)` renders one format (default: the plan's own; a format the plan doesn't list is an
  error naming `formats`); `run_reframe_all(..., aspects=None)` renders every format of the plan.
- The fingerprint takes the format's own path (`path_for`, without other formats' overrides) and its size, so
  adding a format, resizing one or overriding one never touches another's clips (same generation, same inodes).
  `REFRAME_VERSION` 2; meta.json gains `aspect` and per-clip `capped_frames`.
- `load_reframed(project, reel, aspect=None)` defaults to the plan's own format, so callers that don't know about
  formats (the Colorist's stills) keep working. compose checks the format it composes (Task 8 finishes that).
- Tests: golden frame counts and sizes per format, the dot's position per frame in every format, decoded 9:16
  frames equal to the pre-Plan-5 filter's, identities, the cap counter.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_reframe_formats.py`:

```python
"""Plan 5: reframe in every output format of a plan, each format its own generation."""
import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg
from reelfix import KEY_A, camera_dict, dot_clip, frames_entry, plan_dict, project_with_probe, write_reel

from editz import generations
from editz.camera import frame_point, path_for, poses_for
from editz.config import Config, OutputConfig, ReframeConfig
from editz.edit import CameraPath
from editz.mediainfo import count_frames
from editz.raster import run_bytes
from editz.reframe import ReframeError, load_reframed, reframe_base, run_reframe, run_reframe_all

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270", "1:1": "216x216", "4:3": "288x216"}
CFG = Config(output=OutputConfig(sizes=SIZES), reframe=ReframeConfig(interp="line", preset="ultrafast"))
PAN = [{"t": 0.5, "yaw": -20.0, "pitch": 0.0, "fov": 60.0, "ease": "linear"},
       {"t": 2.4, "yaw": 20.0, "pitch": 0.0, "fov": 60.0}]
CLIPS = [{"id": "a", "source": SID, "frames": [5, 25]}]


def _project(tmp_path: Path, formats: list[str], camera: dict | None = None):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    write_reel(project, plan_dict(CLIPS, formats=formats), camera or camera_dict({"a": PAN}))
    return project


def _size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    w, h = out.strip().split(",")
    return int(w), int(h)


def _dot(path: Path, w: int, h: int) -> list[tuple[float, float]]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    out = []
    for f in np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float):
        yy, xx = np.nonzero(f > 100)
        wts = f[yy, xx]
        out.append(((xx * wts).sum() / wts.sum() + 0.5, (yy * wts).sum() / wts.sum() + 0.5))
    return out


@needs_ffmpeg
def test_every_format_frame_accurate_at_its_size(tmp_path: Path):
    """Golden frame counts and sizes per format; the dot (yaw 0, pitch 0) lands where the format's lens puts it
    on every frame (a one-frame slip would be several pixels off)."""
    project = _project(tmp_path, ["16:9", "4:5", "1:1", "4:3"])
    done = run_reframe_all(project, 1, CFG)
    assert list(done) == ["9:16", "16:9", "4:5", "1:1", "4:3"]
    path = CameraPath.model_validate_json(json.dumps(camera_dict({"a": PAN})["clips"]["a"]))
    poses = poses_for(path, [(5 + k) / 10 for k in range(20)], 10.0)
    for aspect, clips in done.items():
        (clip,) = clips
        w, h = CFG.output.size(aspect)
        assert (clip.aspect, clip.frames, count_frames(clip.file), _size(clip.file)) == (aspect, 20, 20, (w, h))
        assert clip.file.parent.parent == reframe_base(project, 1, aspect)
        expected = [frame_point(p, w, h, 0.0, 0.0) for p in poses]
        assert np.abs(np.array(_dot(clip.file, w, h)) - np.array(expected)).max() < 1.5, aspect
    assert (project.root / "reels/1/reframe").is_dir() and (project.root / "reels/1/reframe-16x9").is_dir()
    assert load_reframed(project, 1, "16:9")[1]["aspect"] == "16:9" and load_reframed(project, 1)[1]["width"] == 216
    assert done["16:9"][0].capped == 20 and done["4:5"][0].capped == 0  # fov 60 at 16:9 would be 123 degrees wide


@needs_ffmpeg
def test_legacy_9x16_pixels_are_unchanged(tmp_path: Path):
    """A v1 plan (no formats) renders exactly what the pre-Plan-5 filter rendered (literal filter string from
    main @ 2afb502): decoded frames are identical."""
    still = [{"t": 0.0, "yaw": 10.0, "pitch": -5.0, "fov": 80.0}]
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    write_reel(project, plan_dict(CLIPS), camera_dict({"a": still}))
    (clip,) = run_reframe(project, 1, CFG)
    legacy = tmp_path / "legacy.mp4"
    links = tmp_path / "links"
    links.mkdir()
    for k, i in enumerate(range(5, 25)):
        os.symlink(project.root / "stitched" / KEY_A / "frames" / f"{i}.jpg", links / f"{k:06d}.jpg")
    vf = ("v360@cam=e:flat:yaw=10:pitch=-5:roll=0:d_fov=119.4070:w=216:h=384:reset_rot=1:interp=line,"
          "scale=out_range=tv,format=yuv420p")
    subprocess.run(["ffmpeg", "-v", "error", "-framerate", "10", "-i", str(links / "%06d.jpg"), "-vf", vf,
                    "-frames:v", "20", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
                    "-pix_fmt", "yuv420p", "-color_range", "tv", str(legacy)], check=True)
    decode = lambda p: subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-f", "rawvideo", "-"],  # noqa: E731
                                      capture_output=True, check=True).stdout
    assert decode(clip.file) == decode(legacy)


@needs_ffmpeg
def test_formats_have_independent_identities(tmp_path: Path):
    """Adding formats, resizing one or giving one an override re-renders only that format; the others keep their
    generation and files (same inode)."""
    project = _project(tmp_path, [])
    calls = []

    def run(cmd, timeout, stdin=None):
        calls.append(cmd)
        return run_bytes(cmd, timeout, stdin)

    (first,) = run_reframe_all(project, 1, CFG, run=run)["9:16"]
    gen916 = generations.current(reframe_base(project, 1))
    write_reel(project, plan_dict(CLIPS, formats=["16:9", "4:5"]), camera_dict({"a": PAN}))
    calls.clear()
    done = run_reframe_all(project, 1, CFG, run=run)
    assert [c[0].reused for c in done.values()] == [True, False, False]
    assert generations.current(reframe_base(project, 1)) == gen916
    gen45 = generations.current(reframe_base(project, 1, "4:5"))
    ino45 = done["4:5"][0].file.stat().st_ino

    bigger = Config(output=OutputConfig(sizes={**SIZES, "16:9": "416x234"}), reframe=CFG.reframe)
    done = run_reframe_all(project, 1, bigger, run=run)
    assert [c[0].reused for c in done.values()] == [True, False, True]
    assert _size(done["16:9"][0].file) == (416, 234)

    over = camera_dict({"a": PAN})
    over["clips"]["a"]["overrides"] = {"16:9": [{"t": 0.5, "yaw": 5.0, "pitch": 0.0, "fov": 60.0}]}
    write_reel(project, plan_dict(CLIPS, formats=["16:9", "4:5"]), over)
    done = run_reframe_all(project, 1, bigger, run=run)
    assert [c[0].reused for c in done.values()] == [True, False, True]
    assert done["16:9"][0].commands == 0  # the override is a fixed view
    assert generations.current(reframe_base(project, 1)) == gen916 and first.file.is_file()
    assert generations.current(reframe_base(project, 1, "4:5")) == gen45
    assert done["4:5"][0].file.stat().st_ino == ino45
    path = path_for(CameraPath.model_validate_json(json.dumps(over["clips"]["a"])), "16:9")
    expected = frame_point(poses_for(path, [0.5], 10.0)[0], 416, 234, 0.0, 0.0)
    assert np.abs(np.array(_dot(done["16:9"][0].file, 416, 234)[0]) - np.array(expected)).max() < 1.5


@needs_ffmpeg
def test_cap_is_counted_and_unknown_formats_refused(tmp_path: Path):
    zoom = [{"t": 0.5, "yaw": 0.0, "pitch": 0.0, "fov": 40.0, "ease": "linear"},
            {"t": 2.4, "yaw": 0.0, "pitch": 0.0, "fov": 90.0}]  # 16:9 reaches the 120-degree cap at fov ~57
    project = _project(tmp_path, ["16:9", "4:3"], camera_dict({"a": zoom}))
    done = run_reframe_all(project, 1, CFG)
    capped = done["16:9"][0].capped
    assert 0 < capped < 20 and done["9:16"][0].capped == 0 and done["4:3"][0].capped < capped
    assert load_reframed(project, 1, "16:9")[1]["clips"]["a"]["capped_frames"] == capped
    with pytest.raises(ReframeError, match=r"made in 9:16, 16:9, 4:3, not 4:5; add the format to plan.json's \"formats\""):
        run_reframe_all(project, 1, CFG, aspects=["4:5"])
    with pytest.raises(ReframeError, match=r"no reframed clips in 1:1; run `editz reframe trip --reel 1 --aspects 1:1`"):
        load_reframed(project, 1, "1:1")
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_reframe_formats.py tests/test_reframe.py -q`

Expected: FAIL (`ImportError: cannot import name 'run_reframe_all' from 'editz.reframe'`)

- [ ] **Step 4: Implement**

In `editz/compose.py`, replace:

```python
from editz.beats import BeatsError, beats_for
from editz.captions import CaptionError, build_captions, subject_lookup
```

with:

```python
from editz.beats import BeatsError, beats_for
from editz.camera import path_for
from editz.captions import CaptionError, build_captions, subject_lookup
```

Then replace:

```python
    rgen, rmeta = load_reframed(project, reel)
    for inp in inputs:
        cid = inp.clip.id
        meta = rmeta["clips"].get(cid)
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, camera.clips[cid], cfg.reframe,
                                                                  (rmeta["width"], rmeta["height"])):
```

with:

```python
    rgen, rmeta = load_reframed(project, reel, plan.aspect)
    for inp in inputs:
        cid = inp.clip.id
        meta = rmeta["clips"].get(cid)
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, path_for(camera.clips[cid], plan.aspect),
                                                                  cfg.reframe, (rmeta["width"], rmeta["height"])):
```

In `editz/reframe.py`, replace:

```python
"""editz reframe: each clip's stitched equirect frames -> a 9:16 flat clip, steered frame by frame.
```

with:

```python
"""editz reframe: each clip's stitched equirect frames -> a flat clip per output format, steered frame by frame.
```

Then replace:

```python
Outputs are published as a generation: reels/<n>/reframe/current.json -> gen-<k>/{<clip>.mp4, <clip>.cmd,
meta.json}. A clip whose fingerprint (stitched entry stamp, frames, camera path, [reframe] settings) is unchanged
is hard-linked from the live generation instead of being rendered again.
```

with:

```python
Outputs are published as a generation per format (Plan 5): reels/<n>/reframe/ for 9:16 (where it always was)
and reels/<n>/reframe-<slug>/ for another format (reframe-16x9/), each current.json -> gen-<k>/{<clip>.mp4,
<clip>.cmd, meta.json}. A format's frame size is its [output.sizes] entry; it follows the camera path through
editz.camera.lens (its `overrides` keyframes when it has some), and frames whose horizontal field hit the cap are
counted in meta.json. A clip whose fingerprint (stitched entry stamp, frames, the format's camera path, size,
[reframe] settings) is unchanged is hard-linked from the live generation instead of being rendered again, so
adding or changing one format never touches another's clips.
```

Then replace:

```python
from editz.aspects import DEFAULT_ASPECT
from editz.camera import poses_for, sendcmd_script, v360_filter
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath
from editz.fsutil import read_json, write_json
from editz.mediainfo import MediaError, count_frames
from editz.project import Project
from editz.rate import fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ClipInput, load_reel, reel_dir, resolve_reel

REFRAME_VERSION = 1
```

with:

```python
from editz.aspects import DEFAULT_ASPECT, slug
from editz.camera import capped_frames, path_for, poses_for, sendcmd_script, v360_filter
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath, EditError, load_plan
from editz.fsutil import read_json, write_json
from editz.mediainfo import MediaError, count_frames
from editz.project import Project
from editz.rate import fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ClipInput, load_reel, plan_path, reel_dir, resolve_reel

REFRAME_VERSION = 2  # Plan 5: per-format generations, size in the fingerprint
```

Then replace:

```python
    fingerprint: str
    commands: int  # sendcmd lines (0 = a fixed view)
    reused: bool


def frame_times(inp: ClipInput) -> list[float]:
```

with:

```python
    fingerprint: str
    commands: int  # sendcmd lines (0 = a fixed view)
    reused: bool
    aspect: str = DEFAULT_ASPECT
    capped: int = 0  # frames whose horizontal field of view hit camera.MAX_H_FOV


def frame_times(inp: ClipInput) -> list[float]:
```

Then replace:

```python
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1], "rate": fps_str(inp.rate),
               "path": path.model_dump(mode="json"), "cfg": cfg.model_dump(mode="json"), "size": list(size)}
```

with:

```python
    """`path` is the format's own (camera.path_for): other formats' overrides are not part of its identity."""
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1], "rate": fps_str(inp.rate),
               "path": path.model_dump(mode="json", exclude={"overrides"}), "cfg": cfg.model_dump(mode="json"),
               "size": list(size)}
```

Then replace:

```python
                run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None) -> int:
    """Render one clip at `size` to `out` (atomically); returns the number of sendcmd lines."""
```

with:

```python
                run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None) -> tuple[int, int]:
    """Render one clip at `size` to `out` (atomically); returns (sendcmd lines, frames capped by the lens)."""
```

Then replace:

```python
    return len(script_text.splitlines())


def reframe_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "reframe"


def load_reframed(project: Project, reel: int) -> tuple[Path, dict]:
    """(live generation folder, its meta.json)."""
    gen = generations.current(reframe_base(project, reel))
    if gen is None or not (gen / "meta.json").is_file():
        raise ReframeError(f"reel {reel} has no reframed clips; run `editz reframe {project.name} --reel {reel}`")
    return gen, read_json(gen / "meta.json")
```

with:

```python
    return len(script_text.splitlines()), capped_frames(poses, *size)


def reframe_base(project: Project, reel: int, aspect: str = DEFAULT_ASPECT) -> Path:
    """reels/<n>/reframe (9:16, as before Plan 5) or reels/<n>/reframe-<slug>."""
    name = "reframe" if aspect == DEFAULT_ASPECT else f"reframe-{slug(aspect)}"
    return reel_dir(project, reel) / name


def plan_aspect(project: Project, reel: int) -> str:
    """The format a reel's plan is composed for (9:16 when the plan can't be read)."""
    try:
        return load_plan(plan_path(project, reel)).aspect
    except EditError:
        return DEFAULT_ASPECT


def aspect_flag(aspect: str) -> str:
    return "" if aspect == DEFAULT_ASPECT else f" --aspects {aspect}"


def load_reframed(project: Project, reel: int, aspect: str | None = None) -> tuple[Path, dict]:
    """(live generation folder, its meta.json) of one format (default: the plan's own)."""
    aspect = aspect or plan_aspect(project, reel)
    gen = generations.current(reframe_base(project, reel, aspect))
    if gen is None or not (gen / "meta.json").is_file():
        raise ReframeError(f"reel {reel} has no reframed clips in {aspect}; run `editz reframe {project.name} "
                           f"--reel {reel}{aspect_flag(aspect)}`")
    return gen, read_json(gen / "meta.json")


def check_formats(plan, reel: int, aspects: list[str]) -> None:
    missing = [a for a in aspects if a not in plan.outputs()]
    if missing:
        raise ReframeError(f"reel {reel} is made in {', '.join(plan.outputs())}, not {', '.join(missing)}; add the "
                           "format to plan.json's \"formats\" (or `editz run --aspects`)")
```

Then replace:

```python
def run_reframe(project: Project, reel: int, cfg: Config, force: bool = False, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None) -> list[ReframedClip]:
    plan, camera = load_reel(project, reel)
    inputs = resolve_reel(project, plan, camera)
    base = reframe_base(project, reel)
    live = generations.current(base)
    old = read_json(live / "meta.json")["clips"] if live and (live / "meta.json").is_file() else {}
    size = cfg.output.size(DEFAULT_ASPECT)
    prints = {i.clip.id: fingerprint(i, camera.clips[i.clip.id], cfg.reframe, size) for i in inputs}
```

with:

```python
def run_reframe_all(project: Project, reel: int, cfg: Config, aspects: list[str] | None = None, force: bool = False,
                    run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None
                    ) -> dict[str, list[ReframedClip]]:
    """Every format of the plan (or just `aspects`), each in its own generation."""
    plan, _ = load_reel(project, reel)
    aspects = aspects or plan.outputs()
    check_formats(plan, reel, aspects)
    return {a: run_reframe(project, reel, cfg, force, run, count, aspect=a) for a in aspects}


def run_reframe(project: Project, reel: int, cfg: Config, force: bool = False, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None, aspect: str | None = None) -> list[ReframedClip]:
    """One format (default: the plan's own)."""
    plan, camera = load_reel(project, reel)
    aspect = aspect or plan.aspect
    check_formats(plan, reel, [aspect])
    inputs = resolve_reel(project, plan, camera)
    base = reframe_base(project, reel, aspect)
    live = generations.current(base)
    old = read_json(live / "meta.json")["clips"] if live and (live / "meta.json").is_file() else {}
    size = cfg.output.size(aspect)
    paths = {i.clip.id: path_for(camera.clips[i.clip.id], aspect) for i in inputs}
    prints = {i.clip.id: fingerprint(i, paths[i.clip.id], cfg.reframe, size) for i in inputs}
```

Then replace:

```python
                             old[c]["commands"], True) for c in prints]
```

with:

```python
                             old[c]["commands"], True, aspect, old[c].get("capped_frames", 0)) for c in prints]
```

Then replace:

```python
                commands, reused = old[cid]["commands"], True
            else:
                commands, reused = render_clip(inp, camera.clips[cid], cfg.reframe, size, out, run, count), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "width": size[0],
```

with:

```python
                commands, capped, reused = old[cid]["commands"], old[cid].get("capped_frames", 0), True
            else:
                (commands, capped), reused = render_clip(inp, paths[cid], cfg.reframe, size, out, run, count), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands,
                         "capped_frames": capped}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused, aspect, capped))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "aspect": aspect, "width": size[0],
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_reframe_formats.py tests/test_reframe.py -q`

Expected: PASS (`12 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/compose.py editz/reframe.py tests/test_reframe_formats.py
git commit -m "feat: reframe every output format, one generation per format"
```

---

### Task 7: Text sizes follow the short side; `text-preview --aspect`

**Files:**
- Modify: `editz/ass.py`
- Modify: `editz/captions.py`
- Modify: `editz/cli.py`
- Modify: `editz/textpreview.py`
- Modify: `tests/test_ass.py` (test)
- Create: `tests/test_textpreview_formats.py` (test)

- [ ] **Step 1: Decisions**

- `ass.reference_height(frame) = min(frame) * 1920 / 1080`: role sizes and minimums scale with the short side.
  For any 9:16 frame this equals its height (unchanged); 4:5 and 1:1 at 1080 wide get the 9:16 sizes (the same
  wrapping), 1080p 16:9 gets 56 px captions (5% of the height) instead of 31 px.
- `text_preview(..., aspect=)` warns when the size isn't that format; `editz text-preview --aspect 16:9` uses the
  format's size and its platforms' zone at that format.
- A libass render of a long lower third in 16:9 and 4:5 must stay inside each format's safe zone.

- [ ] **Step 2: Write the failing tests**

In `tests/test_ass.py`, replace:

```python
    assert metrics.width("é", 120) == pytest.approx(60.0)
```

with:

```python
    assert metrics.width("é", 120) == pytest.approx(60.0)


def test_text_scales_with_the_short_side():
    """Plan 5: a format's text is as large as in the 9:16 frame with the same short side."""
    from editz.ass import reference_height
    assert reference_height((1080, 1920)) == 1920 and reference_height((216, 384)) == 384
    assert reference_height((1920, 1080)) == reference_height((1080, 1350)) == reference_height((1080, 1080)) == 1920
    assert [default_size("caption", reference_height(f)) for f in ((1920, 1080), (384, 216))] == [56, 11]
    assert min_size("hook", reference_height((1280, 720))) == 48
```

Create `tests/test_textpreview_formats.py`:

```python
"""Plan 5: text previews (and so captions) in landscape and feed formats, through libass."""
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font
from images import flat
from typer.testing import CliRunner

from editz.cli import app
from editz.config import Config
from editz.fonts import add_font, find_family, load_catalog
from editz.platforms import safe_rect, safe_zone_for
from editz.raster import read_rgb
from editz.textpreview import FFMPEG_FULL, TextSpec, has_ass_filter, text_preview


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if shutil.which(c) and has_ass_filter(c):
            return c
    return None


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
@pytest.mark.parametrize(("aspect", "size", "platform"), [("16:9", (960, 540), "youtube"), ("4:5", (540, 675), "feed")])
def test_libass_renders_long_text_inside_each_formats_safe_zone(tmp_path: Path, aspect, size, platform):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    display = find_family(load_catalog(root), "Test Display")
    w, h = size
    cfg = Config()
    zone = safe_zone_for(cfg, [platform], aspect)
    still = flat(tmp_path / "b.png", "black", w, h)
    text = "a long lower third that has to wrap onto more lines in this format"
    report = text_preview(still, tmp_path / "o.png", [TextSpec("caption", text, display, position="bottom",
                                                               preset="outline")],
                          cfg, root, zone, [platform], size=size, aspect=aspect)
    (item,) = report["items"]
    assert report["warnings"] == [] and item["inside_safe_zone"] and len(item["lines"]) >= 2
    assert item["size"] == 28  # 56 px at a 1080 short side, here 540
    img = read_rgb(tmp_path / "o.png", w, h).mean(axis=2)
    rect = safe_rect(zone, w, h)
    ys, xs = np.nonzero(img > 0.5)
    assert len(xs) and rect.x0 <= xs.min() and xs.max() < rect.x1 and rect.y0 <= ys.min() and ys.max() < rect.y1


def test_cli_text_preview_takes_a_format(tmp_path: Path):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Hook Face"), ["bold"], ["display"])
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nfonts_dir = "{root}"\n')
    still = flat(tmp_path / "s.png", "black", 64, 36)
    r = CliRunner().invoke(app, ["text-preview", str(still), "--font", "Hook Face", "--hook", "go", "--aspect",
                                 "16:9", "--no-render"], env={"EDITZ_CONFIG": str(cfg)})
    assert r.exit_code == 0, r.output
    report = json.loads(r.output)
    assert (report["aspect"], report["size"], report["platforms"]) == ("16:9", [1920, 1080], ["youtube"])
    assert report["safe_zone"] == {"top": 0.05, "bottom": 0.12, "left": 0.05, "right": 0.05}
    r = CliRunner().invoke(app, ["text-preview", str(still), "--font", "Hook Face", "--hook", "go", "--aspect",
                                 "4:5", "--platform", "shorts", "--no-render"], env={"EDITZ_CONFIG": str(cfg)})
    assert r.exit_code == 1 and "shorts takes 9:16" in r.output
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_ass.py tests/test_textpreview_formats.py tests/test_textpreview.py tests/test_cli_text.py -q`

Expected: FAIL (`ImportError: cannot import name 'reference_height' from 'editz.ass'`)

- [ ] **Step 4: Implement**

In `editz/ass.py`, replace:

```python
captions >= 48 px at 1080x1920) are ASS font sizes, scaled with the frame height. libass sizes fonts the way
```

with:

```python
captions >= 48 px at 1080x1920) are ASS font sizes, scaled with the frame height. Other output formats (Plan 5)
scale with their SHORT side instead, through reference_height(): text is as large as in the 9:16 frame with the
same short side, so a caption wraps the same in 9:16, 4:5 and 1:1, and is 56 px (5% of the height) in 1080p 16:9. libass sizes fonts the way
```

Then replace:

```python
def min_size(role: str, frame_height: int) -> int:
    return round(MIN_SIZE[role] * frame_height / REFERENCE_HEIGHT)


def default_size(role: str, frame_height: int) -> int:
```

with:

```python
def reference_height(frame: tuple[int, int]) -> float:
    """The height of the 9:16 frame with this frame's short side: what min_size/default_size scale with."""
    return min(frame) * REFERENCE_HEIGHT / 1080


def min_size(role: str, frame_height: float) -> int:
    return round(MIN_SIZE[role] * frame_height / REFERENCE_HEIGHT)


def default_size(role: str, frame_height: float) -> int:
```

In `editz/captions.py`, replace:

```python
        size = st.size or ass.default_size(cue.role, h)
        floor = ass.min_size(cue.role, h)
```

with:

```python
        size = st.size or ass.default_size(cue.role, ass.reference_height(frame))
        floor = ass.min_size(cue.role, ass.reference_height(frame))
```

In `editz/cli.py`, replace:

```python
from editz.platforms import PlatformError, safe_zone_for, select_platforms
```

with:

```python
from editz.aspects import AspectError, check_aspect
from editz.platforms import PlatformError, safe_zone_for, select_outputs
```

Then replace:

```python
    hook_size: Annotated[int | None, typer.Option("--hook-size", help="px (min 72 at 1920 tall).")] = None,
    caption_size: Annotated[int | None, typer.Option("--caption-size", help="px (min 48 at 1920 tall).")] = None,
```

with:

```python
    hook_size: Annotated[int | None, typer.Option("--hook-size", help="px (min 72 at 1080 short side).")] = None,
    caption_size: Annotated[int | None, typer.Option("--caption-size", help="px (min 48 at 1080 short side).")] = None,
```

Then replace:

```python
    size: Annotated[str, typer.Option("--size", help="Frame WxH.")] = "1080x1920",
    ass_out: Annotated[Path | None, typer.Option("--ass-out", help="Also save the .ass file here.")] = None,
    no_render: Annotated[bool, typer.Option("--no-render", help="Layout + contrast + .ass only (no libass).")] = False,
) -> None:
    """Render hook/caption/CTA text on a still with a font pair (ASS via libass, as compose does); JSON report."""
    cfg, _ = _load_config()
    try:
        names = select_platforms(cfg, platforms, platform)
        zone = safe_zone_for(cfg, names)
```

with:

```python
    aspect: Annotated[str | None, typer.Option("--aspect", help="Output format, e.g. 16:9 (default: [output] "
                                                                "default_aspect): its size and safe zones.")] = None,
    size: Annotated[str | None, typer.Option("--size", help="Frame WxH (default: the format's size).")] = None,
    ass_out: Annotated[Path | None, typer.Option("--ass-out", help="Also save the .ass file here.")] = None,
    no_render: Annotated[bool, typer.Option("--no-render", help="Layout + contrast + .ass only (no libass).")] = False,
) -> None:
    """Render hook/caption/CTA text on a still with a font pair (ASS via libass, as compose does); JSON report."""
    cfg, _ = _load_config()
    try:
        fmt = check_aspect(aspect) if aspect else cfg.output.default_aspect
    except AspectError as e:
        raise typer.BadParameter(str(e)) from e
    try:
        names = select_outputs(cfg, [fmt], platforms, platform)[fmt]
        zone = safe_zone_for(cfg, names, fmt)
```

Then replace:

```python
        report = text_preview(still, out, specs, cfg, fonts_root(cfg), zone, names, size=_parse_size(size),
                              show_safe_zone=show_safe_zone, ass_out=ass_out, render=not no_render)
```

with:

```python
        report = text_preview(still, out, specs, cfg, fonts_root(cfg), zone, names,
                              size=_parse_size(size) or cfg.output.size(fmt), show_safe_zone=show_safe_zone,
                              ass_out=ass_out, render=not no_render, aspect=fmt)
```

In `editz/textpreview.py`, replace:

```python
from editz import ass
from editz.config import Config, SafeZone
```

with:

```python
from editz import ass
from editz.aspects import DEFAULT_ASPECT, ratio
from editz.config import Config, SafeZone
```

Then replace:

```python
    styles: dict[str, tuple[str, float, bool, ass.TextStyle]] = {}
    events: list[ass.Event] = []
    report: list[dict] = []
    fonts: list[Path] = []
    for i, spec in enumerate(specs):
        size = spec.size or ass.default_size(spec.role, height)
        floor = ass.min_size(spec.role, height)
```

with:

```python
    text_height = ass.reference_height(frame)  # role sizes scale with the short side (Plan 5)
    styles: dict[str, tuple[str, float, bool, ass.TextStyle]] = {}
    events: list[ass.Event] = []
    report: list[dict] = []
    fonts: list[Path] = []
    for i, spec in enumerate(specs):
        size = spec.size or ass.default_size(spec.role, text_height)
        floor = ass.min_size(spec.role, text_height)
```

Then replace:

```python
    run: BytesRunner = run_bytes,
) -> dict:
```

with:

```python
    run: BytesRunner = run_bytes,
    aspect: str = DEFAULT_ASPECT,
) -> dict:
```

Then replace:

```python
    warnings = [] if abs(w / h - 9 / 16) < 0.01 else [
        f"frame {w}x{h} is not 9:16; safe-zone margins are applied as fractions of each dimension"]
    report = {"warnings": warnings, "out": str(out) if render else None, "ass": str(ass_out) if ass_out else None, "size": [w, h],
```

with:

```python
    warnings = [] if abs((w / h) / ratio(aspect) - 1) < 0.01 else [
        f"frame {w}x{h} is not {aspect}; safe-zone margins are applied as fractions of each dimension"]
    report = {"warnings": warnings, "out": str(out) if render else None, "ass": str(ass_out) if ass_out else None,
              "aspect": aspect, "size": [w, h],
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_ass.py tests/test_textpreview_formats.py tests/test_textpreview.py tests/test_cli_text.py -q`

Expected: PASS (`42 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/ass.py editz/captions.py editz/cli.py editz/textpreview.py tests/test_ass.py tests/test_textpreview_formats.py
git commit -m "feat: text sizes follow the short side; text-preview --aspect"
```

---

### Task 8: Compose every output format: own frames, zones, subjects and placements

**Files:**
- Modify: `editz/captions.py`
- Modify: `editz/compose.py`
- Modify: `editz/edit.py`
- Create: `tests/test_compose_formats.py` (test)

- [ ] **Step 1: Decisions**

- `compose_base(project, reel, aspect)`: `compose/` for 9:16, `compose-<slug>/` otherwise;
  `run_compose(..., aspect=None)` and `run_compose_all(..., aspects=None)`; `load_draft(..., aspect=None)`.
- A format is composed from its own reframed clips (checked against the fingerprint at the format's configured
  size), its platforms' zones at that format (`select_outputs` over the plan's formats), its own subject boxes
  (`subject_lookup(..., aspect)`: the format's path and lens), and its own sampled frames (analysis size scaled
  from the short side). Nothing is stretched from 9:16.
- Its fingerprint leaves out the plan's other formats and every placement (`formats: [], aspect: <this>`), so
  adding a format keeps the 9:16 draft cached; a placement is written back to `placed` (own format) or
  `placements[<format>]`.
- **Sizes are format-local (review P5-C1):** an explicit `CueStyle.size` is px at a 1080 short side and scales
  with the format's own short side, like the role defaults; resizing the main format leaves another format's
  draft cached, and a forced re-render lays its text out identically.
- `framing_report()` lists subjects a non-main format loses (`compose.json` `framing`), with `capped_frames`.
- **One fingerprint for compose and resume.** Everything a draft is made from (reframed clips at the format's
  size, plan, look, music, fonts catalog, safe zones, `[placement]`, tracks, ...) is computed by `prepare()`;
  `run_compose` uses it as its cache key and `compose_current()` lets a resumed `editz run` ask "would compose
  make another draft now?" with exactly the same definition (no lighter second digest).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_compose_formats.py`:

```python
"""Plan 5: compose every output format of one edit, each from its own frames, zones and subjects."""
import json
import shutil
from pathlib import Path

import pytest
from fontfix import make_font
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.camera import Pose, frame_point
from editz.captions import subject_lookup
from editz.compose import compose_base, load_draft, run_compose, run_compose_all
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
from editz.edit import CameraFile, ClipPlan, load_plan
from editz.ffprobe import probe_file
from editz.fonts import add_font
from editz.platforms import safe_rect, safe_zone_for
from editz.project import Project
from editz.reel import ClipInput
from editz.reframe import run_reframe_all
from editz.textpreview import FFMPEG_FULL, has_ass_filter
from editz.timeline import reel_timeline

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270", "1:1": "216x216"}
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]
CLIPS = [{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}]
LONG = ("a long lower third that has to wrap onto several lines in every format, landscape or portrait, "
        "and still stay clear of the platform buttons")
TEXT = {"cues": [{"role": "hook", "text": "WATCH THIS", "start_s": 0.0, "end_s": 2.0},
                 {"role": "caption", "text": LONG, "start_s": 2.0, "end_s": 4.0}],
        "fonts": {"display": "Test Display", "body": "Test Body"}}
TRACK = {"version": 2, "space": "stitched", "input": "k", "input_fingerprint": "k", "stabilization": {},
         "source": SID, "from_s": 0.0, "to_s": 12.0, "fps": 5.0, "model": "fake", "views": [], "primary": 1,
         "tracks": [{"id": 1, "label": "rider", "score": 1.0, "samples": [
             {"t": t / 5, "yaw": 20.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 30.0, "conf": 0.9} for t in range(60)]},
             {"id": 2, "label": "kite", "score": 1.0, "samples": [
                 {"t": t / 5, "yaw": -5.0, "pitch": 47.0, "w_deg": 4.0, "h_deg": 4.0, "conf": 0.9}
                 for t in range(60)]}]}


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if shutil.which(c) and has_ass_filter(c):
            return c
    return None


def cfg_for(tmp_path: Path, sizes: dict = SIZES) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                    fonts_dir=tmp_path / "fonts"),
                  output=OutputConfig(sizes=sizes), reframe=ReframeConfig(interp="line", preset="ultrafast"),
                  placement=PlacementConfig(analysis_width=108))


def reel(tmp_path: Path, formats: list[str], camera: dict | None = None, **plan_over) -> Project:
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict(CLIPS, fps=30, formats=formats, **plan_over)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera or camera_dict({"a": KF, "b": KF}))
    return project


def test_subject_boxes_are_projected_in_each_formats_own_frame(tmp_path: Path):
    """Caption avoidance in 16:9 uses the 16:9 lens and the 16:9 override, never a stretched 9:16 box."""
    project = Project(tmp_path, None)
    (tmp_path / "tracks" / SID).mkdir(parents=True)
    (tmp_path / "tracks" / SID / "s.json").write_text(json.dumps(TRACK))
    path = {"space": "stitched", "source": SID, "keyframes": KF, "smoothing_s": 0.0, "track": f"tracks/{SID}/s.json",
            "subjects": [1], "overrides": {"16:9": [{"t": 0.0, "yaw": 20.0, "pitch": 0.0, "fov": 70.0}]}}
    camera = CameraFile.model_validate_json(json.dumps({"version": 1, "clips": {"a": path}}))
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 30]}))
    inp = ClipInput(clip, "k", "frames", 10.0, 0, 30, tuple(Path(f"{i}.jpg") for i in range(30)), None, 0, {}, "s")
    timings = reel_timeline([(clip, 10.0, 0, 30)], 30, "none", "blend")
    (portrait,) = subject_lookup(project, camera, [inp], timings, (1080, 1920), aspect="9:16")(1.0)
    (landscape,) = subject_lookup(project, camera, [inp], timings, (1920, 1080), aspect="16:9")(1.0)
    assert (portrait[0] + portrait[2]) / 2 == pytest.approx(frame_point(Pose(0, 0, 70), 1080, 1920, 20, 0)[0], abs=5)
    assert (landscape[0] + landscape[2]) / 2 == pytest.approx(960, abs=5)  # the override looks at the rider
    assert landscape[3] <= 1080 and portrait[3] <= 1920


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_every_format_gets_its_own_draft_and_caption_layout(tmp_path: Path):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    cfg = cfg_for(tmp_path)
    project = reel(tmp_path, ["16:9", "4:5"], **TEXT)
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg)
    assert list(reports) == ["9:16", "16:9", "4:5"]
    plan = load_plan(project.root / "reels/1/plan.json")
    for aspect, report in reports.items():
        w, h = cfg.output.size(aspect)
        draft = Path(report["draft"])
        assert draft.parent.parent == compose_base(project, 1, aspect) and report["aspect"] == aspect
        info = probe_file(draft)
        assert (info.width, info.height, report["frames"], report["text"]) == (w, h, 120, "rendered")
        rect = safe_rect(safe_zone_for(cfg, report["platforms"], aspect), w, h)
        assert report["safe_rect"] == [rect.x0, rect.y0, rect.x1, rect.y1]
        assert f"PlayResX: {w}\nPlayResY: {h}" in (draft.parent / "text.ass").read_text()
        for item in report["captions"]:  # the long caption wraps, and stays inside this format's safe zone
            x0, y0, x1, y1 = item["box"]
            assert item["inside_safe_zone"] and rect.contains(x0, y0, x1, y1)
        assert len(report["captions"][1]["lines"]) >= 2
        placed = plan.placed_in(plan.cues[1], aspect)
        assert placed is not None and placed.x == pytest.approx(report["captions"][1]["x"], abs=1e-3)
    assert reports["16:9"]["platforms"] == ["youtube"] and reports["4:5"]["platforms"] == ["feed"]
    assert set(plan.cues[0].placements) == {"16:9", "4:5"}
    again = run_compose_all(project, 1, cfg)
    assert all(r.get("cached") for r in again.values())  # write-backs don't count as changes
    assert load_draft(project, 1, "4:5")[1]["fingerprint"] == reports["4:5"]["fingerprint"]


@needs_ffmpeg
def test_adding_or_changing_a_format_leaves_the_others_alone(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project = reel(tmp_path, [])
    run_reframe_all(project, 1, cfg)
    first = run_compose(project, 1, cfg)
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    (project.root / "reels/1/plan.json").write_text(json.dumps({**plan, "formats": ["16:9", "4:5"]}))
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg)
    assert reports["9:16"].get("cached") and reports["9:16"]["draft"] == first["draft"]
    assert not reports["16:9"].get("cached") and not reports["4:5"].get("cached")
    resized = cfg_for(tmp_path, {**SIZES, "16:9": "416x234"})
    run_reframe_all(project, 1, resized)
    again = run_compose_all(project, 1, resized)
    assert [bool(r.get("cached")) for r in again.values()] == [True, False, True]
    assert probe_file(Path(again["16:9"]["draft"])).width == 416
    assert again["4:5"]["draft"] == reports["4:5"]["draft"]


@needs_ffmpeg
def test_framing_report_names_subjects_a_format_loses(tmp_path: Path):
    camera = camera_dict({"a": KF, "b": KF}, track=f"tracks/{SID}/s.json")
    project = reel(tmp_path, ["16:9", "4:5"], camera)
    (project.root / "tracks" / SID).mkdir(parents=True)
    (project.root / "tracks" / SID / "s.json").write_text(json.dumps(TRACK))
    cfg = cfg_for(tmp_path)
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg, no_text=True)
    assert reports["9:16"]["framing"] == [] and reports["4:5"]["framing"] == []
    lost = reports["16:9"]["framing"]
    assert {(x["clip"], x["track"], x["label"], x["major"]) for x in lost} == {("a", 2, "kite", True),
                                                                            ("b", 2, "kite", True)}
    assert reports["16:9"]["capped_frames"] == 40 and reports["4:5"]["capped_frames"] == 0


@needs_ffmpeg
def test_resizing_the_main_format_never_changes_another_formats_text(tmp_path: Path):
    """Sizes come from each format's own frame: an explicit style size is px at a 1080 short side. Resizing 9:16
    leaves the 16:9 draft cached, and a forced 16:9 re-render lays the text out exactly as the cached one."""
    from test_compose import fake_libass
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    styles = {"caption": {"font": "body", "size": 100}}
    project = reel(tmp_path, ["16:9"], **TEXT, styles=styles)

    def with_libass(cfg):
        return cfg.model_copy(update={"text": cfg.text.model_copy(update={"ffmpeg": Path("/opt/libass/ffmpeg")})})

    cfg = with_libass(cfg_for(tmp_path))
    run_reframe_all(project, 1, cfg)
    first = run_compose_all(project, 1, cfg, run=fake_libass)
    assert first["16:9"]["captions"][1]["requested_size"] == 20  # 100 px at 1080 -> 20 at a 216 short side
    bigger = with_libass(cfg_for(tmp_path, {**SIZES, "9:16": "432x768"}))
    run_reframe_all(project, 1, bigger)
    again = run_compose_all(project, 1, bigger, run=fake_libass)
    assert not again["9:16"].get("cached") and again["9:16"]["captions"][1]["requested_size"] == 40
    assert again["16:9"].get("cached") and again["16:9"]["fingerprint"] == first["16:9"]["fingerprint"]
    forced = run_compose(project, 1, bigger, force=True, run=fake_libass, aspect="16:9")
    assert forced["fingerprint"] == first["16:9"]["fingerprint"]
    assert [(c["size"], c["box"]) for c in forced["captions"]] == [(c["size"], c["box"]) for c in first["16:9"]["captions"]]
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_compose_formats.py tests/test_compose.py tests/test_captions.py -q`

Expected: FAIL (`ImportError: cannot import name 'run_compose_all' from 'editz.compose'`)

- [ ] **Step 4: Implement**

In `editz/captions.py`, replace:

```python
becomes one ASS event with its entry animation. Rendering is compose's job (libass).
"""
```

with:

```python
becomes one ASS event with its entry animation. Rendering is compose's job (libass).

Output formats (Plan 5): compose builds the captions once per format, on that format's own textless video,
safe rect and subject boxes (the subjects projected through that format's lens and camera path), so nothing is
stretched from 9:16. A format's auto placement is kept in the cue's `placed` (the plan's own format) or
`placements[<format>]` (the others). Every size is derived from the format's OWN frame, never from another
format's: an explicit style size is px at a 1080 short side (the 1080x1920 reference frame) and, like the role
defaults and minimums, scales with the frame's short side (ass.reference_height). So resizing one format never
changes another's text, and a format's fingerprint (its frame size) covers everything its text depends on.
"""
```

Then replace:

```python
from editz.camera import poses_for
```

with:

```python
from editz.aspects import DEFAULT_ASPECT
from editz.camera import path_for, poses_for
```

Then replace:

```python
                   frame: tuple[int, int], step: float = 0.01) -> Subjects:
    """reel time -> subject boxes in the reframed frame (through each clip's per-frame camera poses)."""
    per_clip = []
    for inp, tm in zip(inputs, timings):
        path = camera.clips[inp.clip.id]
        tracks, fps = load_tracks(project, path)
        poses = poses_for(path, frame_times(inp), float(inp.rate), step) if tracks else []
```

with:

```python
                   frame: tuple[int, int], step: float = 0.01, aspect: str = DEFAULT_ASPECT) -> Subjects:
    """reel time -> subject boxes in one format's reframed frame (through the per-frame poses of the camera path
    that format follows)."""
    per_clip = []
    for inp, tm in zip(inputs, timings):
        path = camera.clips[inp.clip.id]
        tracks, fps = load_tracks(project, path)
        poses = poses_for(path_for(path, aspect), frame_times(inp), float(inp.rate), step) if tracks else []
```

Then replace:

```python
                   track_shas: dict | None = None) -> Captions:
```

with:

```python
                   track_shas: dict | None = None, aspect: str | None = None) -> Captions:
    aspect = aspect or plan.aspect
```

Then replace:

```python
    aw = pc.analysis_width
```

with:

```python
    aw = max(16, round(pc.analysis_width * w / min(w, h) / 2) * 2)  # analysis_width is for the short side
```

Then replace:

```python
        size = st.size or ass.default_size(cue.role, ass.reference_height(frame))
        floor = ass.min_size(cue.role, ass.reference_height(frame))
```

with:

```python
        ref = ass.reference_height(frame)
        size = round(st.size * ref / ass.REFERENCE_HEIGHT) if st.size else ass.default_size(cue.role, ref)
        floor = ass.min_size(cue.role, ref)
```

Then replace:

```python
            if cue.placed is not None and cue.placed.basis == basis and not replace:
                spot = Spot(cue.placed.x, cue.placed.y, cue.placed.align, lay((cue.placed.x, cue.placed.y),
                                                                              cue.placed.align))
```

with:

```python
            old = plan.placed_in(cue, aspect)
            if old is not None and old.basis == basis and not replace:
                spot = Spot(old.x, old.y, old.align, lay((old.x, old.y), old.align))
```

In `editz/compose.py`, replace:

```python
"""editz compose: reframed clips -> speed ramps -> one graded 9:16 video -> captions -> music -> draft.mp4.
```

with:

```python
"""editz compose: reframed clips -> speed ramps -> one graded video -> captions -> music -> draft.mp4, per format.
```

Then replace:

```python
Outputs are a generation: reels/<n>/compose/current.json -> gen-<k>/{video.mp4, music.m4a, text.ass,
draft.mp4, compose.json}. A run whose inputs are unchanged reuses the live generation.
"""
import hashlib
import json
import os
import tempfile
from fractions import Fraction
from pathlib import Path

from editz import generations
from editz.audio import AudioError, loudness, render_bed
from editz.beats import BeatsError, beats_for
from editz.camera import path_for
from editz.captions import CaptionError, build_captions, subject_lookup
from editz.config import Config, fonts_root, luts_root, music_root
from editz.edit import EditError, Point, ReelPlan, load_plan, save_model
from editz.fonts import catalog_path
from editz.fsutil import read_json, write_json
from editz.grade import AppliedLook, look_filter
from editz.library import LibraryError, cube_path, load_entry
from editz.looks import look_seed
from editz.mediainfo import MediaError, count_frames
from editz.music import MusicError, cache_dir, resolve_plan_track
from editz.platforms import PlatformError, safe_rect, safe_zone_for, select_platforms
from editz.project import Project
from editz.rate import fps_json, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import load_reel, plan_path, reel_dir, resolve_reel
from editz.reframe import fingerprint as reframe_fingerprint
from editz.reframe import load_reframed
from editz.textpreview import TextError, libass_ffmpeg
from editz.timeline import ClipTiming, check_beats, cut_times, reel_timeline

COMPOSE_VERSION = 1
```

with:

```python
Outputs are a generation per output format (Plan 5): reels/<n>/compose/ (9:16) or compose-<slug>/, each
current.json -> gen-<k>/{video.mp4, music.m4a, text.ass, draft.mp4, compose.json}. A format is composed from its
own reframed clips, safe zone (its platforms' zones at that format) and subject boxes; its fingerprint leaves out
the plan's other formats, so adding or changing one format reuses the others' drafts. For a format other than
the plan's own, compose.json `framing` lists subjects its camera path loses (editz.framing). A run whose inputs
are unchanged reuses the live generation.
"""
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from editz import generations
from editz.audio import AudioError, loudness, render_bed
from editz.beats import BeatsError, beats_for
from editz.aspects import DEFAULT_ASPECT, slug
from editz.camera import path_for
from editz.captions import CaptionError, build_captions, load_tracks, subject_lookup
from editz.config import Config, fonts_root, luts_root, music_root
from editz.edit import EditError, Point, ReelPlan, load_plan, save_model
from editz.fonts import catalog_path
from editz.framing import lost_subjects
from editz.fsutil import read_json, write_json
from editz.grade import AppliedLook, look_filter
from editz.library import LibraryError, cube_path, load_entry
from editz.looks import look_seed
from editz.mediainfo import MediaError, count_frames
from editz.music import MusicError, cache_dir, resolve_plan_track
from editz.platforms import PlatformError, safe_rect, safe_zone_for, select_outputs
from editz.project import Project
from editz.rate import fps_json, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ReelError, load_reel, plan_path, reel_dir, resolve_reel
from editz.reframe import ReframeError, aspect_flag, check_formats, frame_times, load_reframed, plan_aspect
from editz.reframe import fingerprint as reframe_fingerprint
from editz.textpreview import TextError, libass_ffmpeg
from editz.timeline import ClipTiming, check_beats, cut_times, reel_timeline

COMPOSE_VERSION = 2  # Plan 5: per-format generations
```

Then replace:

```python
def compose_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "compose"


def load_draft(project: Project, reel: int) -> tuple[Path, dict]:
    """(live compose generation, its compose.json)."""
    gen = generations.current(compose_base(project, reel))
    if gen is None or not (gen / "compose.json").is_file() or not (gen / "draft.mp4").is_file():
        raise ComposeError(f"reel {reel} has no draft; run `editz compose {project.name} --reel {reel}`")
```

with:

```python
def compose_base(project: Project, reel: int, aspect: str = DEFAULT_ASPECT) -> Path:
    """reels/<n>/compose (9:16, as before Plan 5) or reels/<n>/compose-<slug>."""
    return reel_dir(project, reel) / ("compose" if aspect == DEFAULT_ASPECT else f"compose-{slug(aspect)}")


def load_draft(project: Project, reel: int, aspect: str | None = None) -> tuple[Path, dict]:
    """(live compose generation, its compose.json) of one format (default: the plan's own)."""
    aspect = aspect or plan_aspect(project, reel)
    gen = generations.current(compose_base(project, reel, aspect))
    if gen is None or not (gen / "compose.json").is_file() or not (gen / "draft.mp4").is_file():
        what = "draft" if aspect == DEFAULT_ASPECT else f"{aspect} draft"
        raise ComposeError(f"reel {reel} has no {what}; run `editz compose {project.name} --reel {reel}"
                           f"{aspect_flag(aspect)}`")
```

Then replace:

```python
def _write_back(project: Project, reel: int, composed: ReelPlan, placed: dict) -> None:
    """Record auto placements in plan.json. The file is read again first, so an edit made while compose ran
    survives: only the `placed` of cues that are still the same cue (role, text, times) are merged in."""
```

with:

```python
def _write_back(project: Project, reel: int, composed: ReelPlan, placed: dict, aspect: str) -> None:
    """Record one format's auto placements in plan.json (`placed` for the plan's own format, `placements` for
    the others). The file is read again first, so an edit made while compose ran survives: only the placements
    of cues that are still the same cue (role, text, times) are merged in."""
```

Then replace:

```python
            new.placed = spot
    save_model(plan_path(project, reel), fresh)


def run_compose(project: Project, reel: int, cfg: Config, mode: str | Point | None = None, replace_text: bool = False,
                no_text: bool = False, allow_off_beat: bool = False, force: bool = False,
                run: BytesRunner = run_bytes) -> dict:
    plan, camera = load_reel(project, reel)
    inputs = resolve_reel(project, plan, camera)
    rgen, rmeta = load_reframed(project, reel, plan.aspect)
    for inp in inputs:
        cid = inp.clip.id
        meta = rmeta["clips"].get(cid)
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, path_for(camera.clips[cid], plan.aspect),
                                                                  cfg.reframe, (rmeta["width"], rmeta["height"])):
            raise ComposeError(f"clip {cid} changed since it was reframed; run `editz reframe {project.name} "
                               f"--reel {reel}`")
```

with:

```python
            if aspect == fresh.aspect:
                new.placed = spot
            else:
                new.placements = {**new.placements, aspect: spot}
    save_model(plan_path(project, reel), fresh)


def run_compose_all(project: Project, reel: int, cfg: Config, aspects: list[str] | None = None,
                    mode: str | Point | None = None, replace_text: bool = False, no_text: bool = False,
                    allow_off_beat: bool = False, force: bool = False, run: BytesRunner = run_bytes) -> dict[str, dict]:
    """Every format of the plan (or just `aspects`): {format: compose report}."""
    plan, _ = load_reel(project, reel)
    aspects = aspects or plan.outputs()
    try:
        check_formats(plan, reel, aspects)
    except ReframeError as e:
        raise ComposeError(str(e)) from e
    return {a: run_compose(project, reel, cfg, mode, replace_text, no_text, allow_off_beat, force, run, aspect=a)
            for a in aspects}


def framing_report(project: Project, camera, inputs, plan: ReelPlan, cfg: Config, aspect: str,
                   size: tuple[int, int]) -> list[dict]:
    """Subjects the shared camera path keeps in the plan's own format but loses in this one (editz.framing)."""
    if aspect == plan.aspect:
        return []
    out = []
    for inp in inputs:
        path = camera.clips[inp.clip.id]
        tracks, track_fps = load_tracks(project, path)
        if tracks:
            out += [lost.as_dict() for lost in lost_subjects(
                inp.clip.id, path, tracks, track_fps, frame_times(inp), float(inp.rate), plan.aspect,
                cfg.output.size(plan.aspect), aspect, size, cfg.reframe.angle_step)]
    return out


@dataclass
class Prepared:
    """Everything a format's draft is made from, and its fingerprint: compose's cache key, and what a resumed
    `editz run` compares (compose_current), so both use one definition."""

    plan: ReelPlan
    camera: object
    aspect: str
    inputs: list
    rgen: Path
    rmeta: dict
    size: tuple[int, int]
    fps: Fraction
    timings: list[ClipTiming]
    frames: int
    duration: float
    track: Path
    info: object
    names: list[str]
    beats_ok: bool
    cuts: list
    rect: object
    applied: AppliedLook | None
    look: str
    text: str
    video_fp: str
    track_shas: dict
    fp: str


def prepare(project: Project, reel: int, cfg: Config, mode: str | Point | None = None, no_text: bool = False,
            allow_off_beat: bool = False, aspect: str | None = None) -> Prepared:
    plan, camera = load_reel(project, reel)
    aspect = aspect or plan.aspect
    try:
        check_formats(plan, reel, [aspect])
    except ReframeError as e:
        raise ComposeError(str(e)) from e
    inputs = resolve_reel(project, plan, camera)
    try:
        rgen, rmeta = load_reframed(project, reel, aspect)
    except ReframeError as e:
        raise ComposeError(str(e)) from e
    for inp in inputs:
        cid = inp.clip.id
        meta = rmeta["clips"].get(cid)
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, path_for(camera.clips[cid], aspect),
                                                                  cfg.reframe, cfg.output.size(aspect)):
            raise ComposeError(f"clip {cid} changed since it was reframed; run `editz reframe {project.name} "
                               f"--reel {reel}{aspect_flag(aspect)}`")
```

Then replace:

```python
        names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
```

with:

```python
        names = select_outputs(cfg, plan.outputs(), platforms=",".join(plan.platforms) or None,
                               platform=plan.platform)[aspect]
```

Then replace:

```python
    rect = safe_rect(safe_zone_for(cfg, names), *size)
```

with:

```python
    rect = safe_rect(safe_zone_for(cfg, names, aspect), *size)
```

Then replace:

```python
    unplaced = plan.model_copy(update={"cues": [c.model_copy(update={"placed": None}) for c in plan.cues]})
    fp = _sha({"video": video_fp, "plan": unplaced.model_dump(mode="json"), "music": info.sha256,
               "fonts": _file_sha(catalog_path(fonts_root(cfg))), "mode": mode.model_dump() if isinstance(mode, Point)
               else mode, "text": text, "platforms": names, "rect": [rect.x0, rect.y0, rect.x1, rect.y1],
               "placement": cfg.placement.model_dump(mode="json"), "tracks": track_shas, "min_contrast": cfg.text.min_contrast})
    base = compose_base(project, reel)
```

with:

```python
    # this format's view of the plan: not its other formats, nor any placement (those are what compose decides)
    unplaced = plan.model_copy(update={"cues": [c.model_copy(update={"placed": None, "placements": {}})
                                                for c in plan.cues], "formats": [], "aspect": aspect})
    fp = _sha({"video": video_fp, "plan": unplaced.model_dump(mode="json"), "music": info.sha256,
               "fonts": _file_sha(catalog_path(fonts_root(cfg))), "mode": mode.model_dump() if isinstance(mode, Point)
               else mode, "text": text, "platforms": names, "rect": [rect.x0, rect.y0, rect.x1, rect.y1],
               "placement": cfg.placement.model_dump(mode="json"), "tracks": track_shas, "min_contrast": cfg.text.min_contrast})
    return Prepared(plan, camera, aspect, inputs, rgen, rmeta, size, fps, timings, frames, duration, track, info, names, beats_ok, cuts, rect, applied, look, text, video_fp, track_shas, fp)


def compose_current(project: Project, reel: int, cfg: Config, aspect: str, mode: str | Point | None = None) -> bool:
    """The live draft of this format is the one compose would make now (same fingerprint, files there): a resumed
    `editz run` skips compose only then. Any change that compose would notice (a safe zone, the font catalog,
    [placement], the look, a resized format, ...) makes it run again."""
    try:
        fp = prepare(project, reel, cfg, mode, allow_off_beat=True, aspect=aspect).fp
    except (ComposeError, EditError, ReelError, ReframeError, OSError, ValueError, KeyError):
        return False
    live = generations.current(compose_base(project, reel, aspect))
    if live is None or not (live / "draft.mp4").is_file() or not (live / "compose.json").is_file():
        return False
    return read_json(live / "compose.json").get("fingerprint") == fp


def run_compose(project: Project, reel: int, cfg: Config, mode: str | Point | None = None, replace_text: bool = False,
                no_text: bool = False, allow_off_beat: bool = False, force: bool = False,
                run: BytesRunner = run_bytes, aspect: str | None = None) -> dict:
    """One format (default: the plan's own)."""
    p = prepare(project, reel, cfg, mode, no_text, allow_off_beat, aspect)
    plan, camera, aspect, inputs, rgen, rmeta = p.plan, p.camera, p.aspect, p.inputs, p.rgen, p.rmeta
    size, fps, timings, frames, duration = p.size, p.fps, p.timings, p.frames, p.duration
    track, info, names, beats_ok, cuts, rect = p.track, p.info, p.names, p.beats_ok, p.cuts, p.rect
    look, text, video_fp, track_shas, fp = p.look, p.text, p.video_fp, p.track_shas, p.fp
    base = compose_base(project, reel, aspect)
```

Then replace:

```python
            subjects = subject_lookup(project, camera, inputs, timings, size, cfg.reframe.angle_step)
            try:
                captions = build_captions(plan, cfg, fonts_root(cfg), video, video_fp, duration, rect, size,
                                          subjects, mode, replace_text, run, track_shas=track_shas)
```

with:

```python
            subjects = subject_lookup(project, camera, inputs, timings, size, cfg.reframe.angle_step, aspect)
            try:
                captions = build_captions(plan, cfg, fonts_root(cfg), video, video_fp, duration, rect, size,
                                          subjects, mode, replace_text, run, track_shas=track_shas, aspect=aspect)
```

Then replace:

```python
        report = {
            "version": COMPOSE_VERSION, "reel": reel, "fingerprint": fp, "video_fingerprint": video_fp,
```

with:

```python
        try:
            framing = framing_report(project, camera, inputs, plan, cfg, aspect, size)
        except CaptionError as e:
            raise ComposeError(str(e)) from e
        report = {
            "version": COMPOSE_VERSION, "reel": reel, "aspect": aspect, "fingerprint": fp, "video_fingerprint": video_fp,
```

Then replace:

```python
            "captions": captions.items if captions else [],
        }
```

with:

```python
            "captions": captions.items if captions else [],
            "framing": framing,
            "capped_frames": sum(m.get("capped_frames", 0) for m in rmeta["clips"].values()),
        }
```

Then replace:

```python
        _write_back(project, reel, plan, captions.placed)
```

with:

```python
        _write_back(project, reel, plan, captions.placed, aspect)
```

In `editz/edit.py`, replace:

```python
    size: Annotated[int, Field(ge=8, le=400)] | None = None  # px at the output height (default: Plan 2c's per role)
```

with:

```python
    # px at a 1080 short side (the 1080x1920 frame); each format scales it with its own short side (Plan 5)
    size: Annotated[int, Field(ge=8, le=400)] | None = None  # default: Plan 2c's per role
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_compose_formats.py tests/test_compose.py tests/test_captions.py -q`

Expected: PASS (`27 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/captions.py editz/compose.py editz/edit.py tests/test_compose_formats.py
git commit -m "feat: compose every output format: own frames, safe zone, subjects and placements; framing report"
```

---

### Task 9: Export one file per (platform, format); reuse; no subsets; no upscaling

**Files:**
- Modify: `editz/export.py`
- Create: `tests/test_export_formats.py` (test)

- [ ] **Step 1: Decisions**

- `plan_outputs()` lists every (platform, format) file of the request: `aspects` (default: the plan's formats) ×
  platforms (named ones fitted to the formats, else the plan's, else each format's own). Each format needs a
  draft from the current plan.json **at the format's current size** (review P5-RENDER-SIZE: a draft of an old
  size is refused, never upscaled); a missing format fails the whole export.
- One generation holds every file; export.json gains `aspects`, `outputs` ({format: [keys]}), `drafts`, and per
  entry `platform`, `aspect`, `fingerprint`. A file whose entry fingerprint (draft, preset, format, size, music)
  is unchanged is hard-linked from the live generation (`reused`), so adding a format or deleting one file
  encodes only that file. `export_current()` is true only when every requested file is there.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_export_formats.py`:

```python
"""Plan 5: export one file per (platform, format); never a silent subset."""
import json
from pathlib import Path

import pytest
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.compose import run_compose_all
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
from editz.export import ExportError, export_current, run_export
from editz.mediainfo import count_frames, ffprobe_json
from editz.raster import run_bytes
from editz.reframe import run_reframe_all

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270", "1:1": "216x216", "4:3": "288x216"}
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]


def _cfg(tmp_path: Path) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                    fonts_dir=tmp_path / "fonts"),
                  output=OutputConfig(sizes=SIZES), reframe=ReframeConfig(interp="line", preset="ultrafast"),
                  placement=PlacementConfig(analysis_width=108))


def _drafted(tmp_path: Path, formats: list[str]):
    cfg = _cfg(tmp_path)
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}],
                     fps=30, formats=formats)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    run_reframe_all(project, 1, cfg)
    run_compose_all(project, 1, cfg)
    return project, cfg


def _set_formats(project, formats):
    path = project.root / "reels/1/plan.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "formats": formats}))


def _size(path: Path) -> tuple[int, int]:
    v = next(s for s in ffprobe_json(path)["streams"] if s["codec_type"] == "video")
    return v["width"], v["height"]


@needs_ffmpeg
def test_every_platform_and_format_conforms(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9", "4:5", "1:1"])
    result = run_export(project, 1, cfg)
    gen = Path(result["dir"])
    assert result["aspects"] == ["9:16", "16:9", "4:5", "1:1"]
    assert result["outputs"] == {"9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"],
                                 "1:1": ["feed-1x1"]}
    for key, entry in result["platforms"].items():
        w, h = cfg.output.size(entry["aspect"])
        assert entry["file"] == f"{key}.mp4" and entry["silent"] == f"{key}_silent.mp4"
        for which in ("file", "silent"):
            assert all(c["ok"] for c in entry["checks"][which].values()), (key, which, entry["checks"][which])
        assert entry["checks"]["file"]["size"]["got"] == f"{w}x{h}" and _size(gen / entry["file"]) == (w, h)
        assert count_frames(gen / entry["file"]) == 120
        assert entry["checks"]["file"]["loudness"]["got"] == pytest.approx(-14.0, abs=1.0)
    assert export_current(project, 1, cfg) is not None


@needs_ffmpeg
def test_platforms_and_formats_must_fit_together(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9"])
    with pytest.raises(ExportError, match="shorts takes 9:16: none of the formats 16:9"):
        run_export(project, 1, cfg, platforms="shorts,youtube", aspects=["16:9"])
    with pytest.raises(ExportError, match="no selected platform takes 16:9"):
        run_export(project, 1, cfg, platforms="reels")
    with pytest.raises(ExportError, match="made in 9:16, 16:9, not 4:5"):
        run_export(project, 1, cfg, aspects=["4:5"])
    only = run_export(project, 1, cfg, platforms="youtube", aspects=["16:9"])
    assert list(only["platforms"]) == ["youtube"]
    assert run_export(project, 1, cfg, platforms="reels,master")["outputs"] == {
        "9:16": ["reels", "master-9x16"], "16:9": ["master-16x9"]}


@needs_ffmpeg
def test_adding_a_format_or_losing_a_file_redoes_only_that_file(tmp_path: Path):
    project, cfg = _drafted(tmp_path, [])
    first = run_export(project, 1, cfg)
    reels = Path(first["dir"]) / "reels.mp4"
    _set_formats(project, ["4:5", "1:1"])
    run_reframe_all(project, 1, cfg)
    run_compose_all(project, 1, cfg)
    assert export_current(project, 1, cfg) is None  # the new formats are missing: not done
    calls = []

    def run(cmd, timeout, stdin=None):
        calls.append(cmd)
        return run_bytes(cmd, timeout, stdin)

    second = run_export(project, 1, cfg, run=run)
    gen = Path(second["dir"])
    assert [k for k, e in second["platforms"].items() if e.get("reused")] == ["reels", "shorts", "tiktok"]
    assert (gen / "reels.mp4").stat().st_ino == reels.stat().st_ino
    (gen / "feed-1x1.mp4").unlink()
    assert export_current(project, 1, cfg) is None
    calls.clear()
    third = run_export(project, 1, cfg, run=run)
    assert [k for k, e in third["platforms"].items() if not e.get("reused")] == ["feed-1x1"]
    assert sorted(third["platforms"]) == ["feed", "feed-1x1", "reels", "shorts", "tiktok"]
    encodes = [c for c in calls if "-c:v" in c and "libx264" in c]
    assert len(encodes) == 1 and encodes[0][-1].endswith(".mp4")
    assert export_current(project, 1, cfg)["fingerprint"] == third["fingerprint"]


@needs_ffmpeg
def test_a_format_without_a_draft_fails_the_whole_export(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9"])
    done = run_export(project, 1, cfg)
    _set_formats(project, ["16:9", "4:3"])  # 4:3 added to the plan but never reframed or composed
    with pytest.raises(ExportError, match=r"no 4:3 draft; run `editz compose trip --reel 1 --aspects 4:3`"):
        run_export(project, 1, cfg)
    assert export_current(project, 1, cfg) is None
    assert json.loads((Path(done["dir"]) / "export.json").read_text())["aspects"] == ["9:16", "16:9"]  # untouched


@needs_ffmpeg
def test_a_draft_of_an_old_size_is_never_upscaled(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9"])
    bigger = cfg.model_copy(update={"output": OutputConfig(sizes={**SIZES, "16:9": "768x432"})})
    with pytest.raises(ExportError, match=r"the 16:9 draft is 384x216, but 16:9 is now 768x432"):
        run_export(project, 1, bigger)
    run_reframe_all(project, 1, bigger)
    run_compose_all(project, 1, bigger)
    assert run_export(project, 1, bigger)["platforms"]["youtube"]["checks"]["file"]["size"]["got"] == "768x432"
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_export_formats.py tests/test_export.py -q`

Expected: FAIL (`TypeError: run_export() got an unexpected keyword argument 'aspects'`)

- [ ] **Step 4: Implement**

In `editz/export.py`, replace:

```python
Layout: reels/<n>/final/current.json -> gen-<k>/{<name>.mp4, <name>_silent.mp4, audio_cue.txt, export.json}.
"""
import hashlib
import json
import struct
```

with:

```python
Output formats (Plan 5): every (platform, format) pair is one file, made from that format's draft at its
[output.sizes] size: a platform's own format keeps the plain name (reels.mp4, youtube.mp4, feed.mp4), another
format gets its slug (feed-1x1.mp4, master-4x3.mp4). All of them live in one generation and one export.json
(`aspects`, `outputs` per format); a file whose draft, preset and size are unchanged is hard-linked from the live
generation, so adding a format or deleting one file re-encodes only what is new or missing. A requested format
without a current draft fails the export: it never publishes a subset.

Layout: reels/<n>/final/current.json -> gen-<k>/{<name>.mp4, <name>_silent.mp4, audio_cue.txt, export.json}.
"""
import hashlib
import json
import os
import shutil
import struct
from dataclasses import dataclass
```

Then replace:

```python
from editz.platforms import PlatformError, select_platforms
from editz.project import Project
from editz.rate import exact_fps, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, render_to, run_bytes
from editz.edit import EditError
from editz.reel import ReelError, load_reel, reel_dir

EXPORT_VERSION = 1
```

with:

```python
from editz.platforms import PlatformError, output_key, output_stem, select_outputs
from editz.project import Project
from editz.rate import exact_fps, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, render_to, run_bytes
from editz.edit import EditError
from editz.reel import ReelError, load_reel, reel_dir
from editz.reframe import aspect_flag

EXPORT_VERSION = 2  # Plan 5: one file per (platform, format)
```

Then replace:

```python
def export_fingerprint(cfg: Config, names: list[str], report: dict) -> str:
    presets = {n: cfg.platforms[n].model_dump(mode="json") for n in names}
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "presets": presets,
                       "size": list(cfg.output.size(DEFAULT_ASPECT)),
                       "music": [report["music"]["track_id"], report["music"]["start_s"]]}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _nonempty(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _complete(live: Path, fp: str) -> dict | None:
    """The live generation's export.json when it is for this fingerprint and every file it lists (each
    platform's video and silent twin, audio_cue.txt) exists and is not empty."""
    try:
        old = json.loads((live / "export.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(old, dict) or old.get("fingerprint") != fp or not old.get("platforms"):
```

with:

```python
@dataclass(frozen=True)
class Output:
    """One file to make: a platform's preset at one format, from that format's draft."""

    key: str  # export.json key: "reels", "feed-1x1"
    platform: str
    aspect: str
    stem: str  # file name stem
    draft: Path
    report: dict  # the format's compose.json
    fingerprint: str  # what the file is made from: its draft, preset, size and music


def entry_fingerprint(cfg: Config, name: str, aspect: str, report: dict) -> str:
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "preset": cfg.platforms[name].model_dump(
        mode="json"), "aspect": aspect, "size": list(cfg.output.size(aspect)),
        "music": [report["music"]["track_id"], report["music"]["start_s"]]}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def export_fingerprint(outputs: list[Output]) -> str:
    """The whole export: every requested (platform, format) file and what it is made from."""
    blob = json.dumps({"v": EXPORT_VERSION, "files": sorted([o.key, o.fingerprint] for o in outputs)})
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def plan_outputs(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
                 aspects: list[str] | None = None) -> list[Output]:
    """Every (platform, format) file the export must hold: `aspects` (default: every format of the plan) times
    the platforms (default: the plan's, else each format's own, platforms.select_outputs). Each format needs a
    draft made from the current plan.json; a missing format is an error, never a smaller export."""
    plan, _ = load_reel(project, reel)
    aspects = aspects or plan.outputs()
    missing = [a for a in aspects if a not in plan.outputs()]
    if missing:
        raise ExportError(f"reel {reel} is made in {', '.join(plan.outputs())}, not {', '.join(missing)}")
    try:
        if platforms or platform:
            chosen = select_outputs(cfg, aspects, platforms=platforms, platform=platform)
        else:  # the plan's platforms cover all its formats: select over all of them, keep the ones asked for
            chosen = select_outputs(cfg, plan.outputs(), platforms=",".join(plan.platforms) or None,
                                    platform=plan.platform)
    except PlatformError as e:
        raise ExportError(str(e)) from e
    out = []
    for a in aspects:
        try:
            draft_dir, report = load_draft(project, reel, a)
        except ComposeError as e:
            raise ExportError(str(e)) from e
        if report.get("plan_digest") != plan_digest(plan):
            which = "the draft" if a == DEFAULT_ASPECT else f"the {a} draft"
            raise ExportError(f"plan.json's clips or music changed since {which} was composed; re-run "
                              f"`editz compose {project.name} --reel {reel}{aspect_flag(a)}` first")
        if tuple(report["size"]) != tuple(cfg.output.size(a)):  # never an upscaled old draft
            w, h = cfg.output.size(a)
            raise ExportError(f"the {a} draft is {report['size'][0]}x{report['size'][1]}, but {a} is now {w}x{h} "
                              f"([output.sizes]); re-run `editz reframe` and `editz compose {project.name} --reel "
                              f"{reel}{aspect_flag(a)}`")
        for n in chosen[a]:
            out.append(Output(output_key(cfg, n, a), n, a, output_stem(cfg, n, a), draft_dir / "draft.mp4", report,
                              entry_fingerprint(cfg, n, a, report)))
    stems = [o.stem for o in out]
    if len(set(stems)) != len(stems):
        raise ExportError(f"two outputs would write the same file name: {sorted(stems)}")
    return out


def _nonempty(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _live(live: Path | None) -> dict:
    """The live export.json (empty when there is none or it can't be read)."""
    try:
        old = json.loads((live / "export.json").read_text()) if live else {}
    except (OSError, ValueError):
        return {}
    return old if isinstance(old, dict) else {}


def _complete(live: Path, fp: str) -> dict | None:
    """The live generation's export.json when it is for this fingerprint and every file it lists (each
    output's video and silent twin, audio_cue.txt) exists and is not empty."""
    old = _live(live)
    if old.get("fingerprint") != fp or not old.get("platforms"):
```

Then replace:

```python
                   platform: str | None = None) -> dict | None:
    """The finished export of this reel for these platforms (None when it has to be made again): the files are
    all there and non-empty, and the export is of the live draft and the selected platforms' presets."""
    try:
        plan, _ = load_reel(project, reel)
        _, report = load_draft(project, reel)
        if platforms or platform:
            names = select_platforms(cfg, platforms=platforms, platform=platform)
        else:
            names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
        live = generations.current(final_base(project, reel))
        if live is None or report.get("plan_digest") != plan_digest(plan):
            return None
        return _complete(live, export_fingerprint(cfg, names, report))
    except (ComposeError, EditError, ReelError, PlatformError, OSError, ValueError, KeyError):
        return None


def run_export(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
               force: bool = False, run: BytesRunner = run_bytes) -> dict:
    plan, _ = load_reel(project, reel)
    try:
        draft_dir, report = load_draft(project, reel)
    except ComposeError as e:
        raise ExportError(str(e)) from e
    draft = draft_dir / "draft.mp4"
    if report.get("plan_digest") != plan_digest(plan):
        raise ExportError("plan.json's clips or music changed since the draft was composed; "
                          f"re-run `editz compose {project.name} --reel {reel}` first")
    try:
        if platforms or platform:
            names = select_platforms(cfg, platforms=platforms, platform=platform)
        else:
            names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
    except PlatformError as e:
        raise ExportError(str(e)) from e
    duration = report["duration_s"]
    too_long = [f"{n} ({cfg.platforms[n].max_duration_s:g}s)" for n in names
                if duration > cfg.platforms[n].max_duration_s]
    if too_long:
        raise ExportError(f"the draft is {duration:g}s, longer than the cap of {', '.join(too_long)}; shorten the plan")
    stems = {n: cfg.platforms[n].filename or n for n in names}
    if len(set(stems.values())) != len(stems):
        raise ExportError(f"two platforms would write the same file name: {stems}")
    fp = export_fingerprint(cfg, names, report)
    base = final_base(project, reel)
    live = generations.current(base)
    if live and not force:
        old = _complete(live, fp)
        if old is not None:
            return {**old, "cached": True}
    gen = generations.new(base)
    try:
        out: dict = {}
        size, fps = tuple(report["size"]), exact_fps(report["fps_exact"])
        out_size = cfg.output.size(DEFAULT_ASPECT)
        target = report["music"]["target_lufs"]
        exact_duration = float(Fraction(report["frames"]) / fps)  # frames / rate: not the report's rounded seconds
        for n in names:
            p = cfg.platforms[n]
            audio = None
            if abs(p.loudness_lufs - target) > 0.05:
                audio = gen / f".{stems[n]}.audio.m4a"
                try:
                    renormalise(draft, audio, p.loudness_lufs, p.true_peak_db, p.audio_kbps, run, exact_duration)
                except AudioError as e:
                    raise ExportError(str(e)) from e
            file, silent = gen / f"{stems[n]}.mp4", gen / f"{stems[n]}_silent.mp4"
            try:
                render_to(file, lambda t: export_cmd(draft, t, p, size, fps, audio, out_size), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {n} failed: {e}") from e
            if audio:
                audio.unlink()
            checks = {"file": check(file, p, out_size, duration, False, fps, run),
                      "silent": check(silent, p, out_size, duration, True, fps, run)}
            bad = [f"{which}.{k}: {v['got']}" for which, c in checks.items() for k, v in c.items() if not v["ok"]]
            if bad:
                raise ExportError(f"{n}: the export doesn't meet its preset: {'; '.join(bad)}")
            out[n] = {"file": file.name, "silent": silent.name, "checks": checks}
        (gen / "audio_cue.txt").write_text(audio_cue(reel, music_root(cfg), report))
        result = {"version": EXPORT_VERSION, "reel": reel, "fingerprint": fp, "draft": str(draft),
                  "duration_s": duration, "platforms": out, "audio_cue": "audio_cue.txt", "dir": str(gen)}
```

with:

```python
                   platform: str | None = None, aspects: list[str] | None = None) -> dict | None:
    """The finished export of this reel (None when it has to be made again): every requested (platform, format)
    file is there and non-empty, made from the live drafts and the presets as they are now."""
    try:
        outputs = plan_outputs(project, reel, cfg, platforms, platform, aspects)
        live = generations.current(final_base(project, reel))
        return _complete(live, export_fingerprint(outputs)) if live else None
    except (ExportError, ComposeError, EditError, ReelError, PlatformError, OSError, ValueError, KeyError):
        return None


def _link(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def run_export(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
               force: bool = False, run: BytesRunner = run_bytes, aspects: list[str] | None = None) -> dict:
    outputs = plan_outputs(project, reel, cfg, platforms, platform, aspects)
    too_long = [f"{o.key} ({cfg.platforms[o.platform].max_duration_s:g}s)" for o in outputs
                if o.report["duration_s"] > cfg.platforms[o.platform].max_duration_s]
    if too_long:
        raise ExportError(f"the draft is {outputs[0].report['duration_s']:g}s, longer than the cap of "
                          f"{', '.join(too_long)}; shorten the plan")
    fp = export_fingerprint(outputs)
    base = final_base(project, reel)
    live = generations.current(base)
    if live and not force:
        old = _complete(live, fp)
        if old is not None:
            return {**old, "cached": True}
    previous = _live(live).get("platforms", {}) if live and not force else {}
    gen = generations.new(base)
    try:
        out: dict = {}
        for o in outputs:
            p, report = cfg.platforms[o.platform], o.report
            file, silent = gen / f"{o.stem}.mp4", gen / f"{o.stem}_silent.mp4"
            old = previous.get(o.key)
            if (old and old.get("fingerprint") == o.fingerprint and old.get("file") == file.name
                    and old.get("silent") == silent.name and _nonempty(live / file.name)
                    and _nonempty(live / silent.name)):  # unchanged: the same file, not a new encode
                _link(live / file.name, file)
                _link(live / silent.name, silent)
                out[o.key] = {**old, "reused": True}
                continue
            size, fps = tuple(report["size"]), exact_fps(report["fps_exact"])
            out_size = cfg.output.size(o.aspect)
            target = report["music"]["target_lufs"]
            duration = report["duration_s"]
            exact_duration = float(Fraction(report["frames"]) / fps)  # frames / rate: not the rounded seconds
            audio = None
            if abs(p.loudness_lufs - target) > 0.05:
                audio = gen / f".{o.stem}.audio.m4a"
                try:
                    renormalise(o.draft, audio, p.loudness_lufs, p.true_peak_db, p.audio_kbps, run, exact_duration)
                except AudioError as e:
                    raise ExportError(str(e)) from e
            try:
                render_to(file, lambda t: export_cmd(o.draft, t, p, size, fps, audio, out_size), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {o.key} failed: {e}") from e
            if audio:
                audio.unlink()
            checks = {"file": check(file, p, out_size, duration, False, fps, run),
                      "silent": check(silent, p, out_size, duration, True, fps, run)}
            bad = [f"{which}.{k}: {v['got']}" for which, c in checks.items() for k, v in c.items() if not v["ok"]]
            if bad:
                raise ExportError(f"{o.key}: the export doesn't meet its preset: {'; '.join(bad)}")
            out[o.key] = {"file": file.name, "silent": silent.name, "platform": o.platform, "aspect": o.aspect,
                          "fingerprint": o.fingerprint, "checks": checks}
        main = outputs[0].report  # the music is the same in every format's draft
        (gen / "audio_cue.txt").write_text(audio_cue(reel, music_root(cfg), main))
        formats = list(dict.fromkeys(o.aspect for o in outputs))
        result = {"version": EXPORT_VERSION, "reel": reel, "fingerprint": fp, "draft": str(outputs[0].draft),
                  "drafts": {o.aspect: str(o.draft) for o in outputs}, "duration_s": main["duration_s"],
                  "aspects": formats, "outputs": {a: [o.key for o in outputs if o.aspect == a] for a in formats},
                  "platforms": out, "audio_cue": "audio_cue.txt", "dir": str(gen)}
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_export_formats.py tests/test_export.py -q`

Expected: PASS (`18 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/export.py tests/test_export_formats.py
git commit -m "feat: export one file per (platform, format); reuse unchanged files; no subset exports"
```

---

### Task 10: `--aspects` / `--aspect` on reframe, compose and export

**Files:**
- Modify: `editz/cli_reel.py`
- Create: `tests/test_cli_reel_formats.py` (test)

- [ ] **Step 1: Decisions**

- `--aspects 9:16,16:9` (or `--aspect 16:9`) picks formats of the plan; neither means every format. Lines are
  prefixed with `[format]` when there are several; single-format output is unchanged.
- reframe prints the cap counter; compose prints framing losses; export's `--platforms` help names each format's
  default platforms.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_cli_reel_formats.py`:

```python
import json
from pathlib import Path

from media import SID, cli_new, click_track, equirect_clip, needs_ffmpeg, write_probe
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, write_reel
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.project import load_project

runner = CliRunner()
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]


def test_format_flags_are_checked(tmp_path: Path):
    cli_new(tmp_path)
    r = runner.invoke(app, ["reframe", "trip", "--aspects", "9:16", "--aspect", "16:9"])
    assert r.exit_code == 2 and "not both" in r.output
    r = runner.invoke(app, ["compose", "trip", "--aspect", "16x9"])
    assert r.exit_code == 2 and "an aspect looks like 9:16" in r.output


@needs_ffmpeg
def test_reframe_compose_export_in_two_formats(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = cli_new(tmp_path)
    config_mod.REPO_ROOT.joinpath("config.toml").write_text(
        f'[paths]\nmusic_dir = "{tmp_path / "music"}"\nfonts_dir = "{tmp_path / "fonts"}"\n'
        '[output.sizes]\n"9:16" = "216x384"\n"16:9" = "384x216"\n[reframe]\ninterp = "line"\npreset = "ultrafast"\n')
    project = load_project(root.parent, "trip")
    write_probe(project, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}],
                     fps=30, formats=["16:9"])
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", seconds=16)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    r = runner.invoke(app, ["reframe", "trip"])
    assert r.exit_code == 0, r.output
    assert "[9:16] a: 20 frames @ 10 fps (fixed view)" in r.output and "[16:9] b: 20 frames" in r.output
    assert "16:9: the horizontal field of view hit the 120-degree cap in 40 frame(s)" in r.output
    r = runner.invoke(app, ["compose", "trip", "--aspect", "16:9"])
    assert r.exit_code == 0, r.output
    assert r.output.startswith("2 clip(s), 120 frames, 4 s @ 30 fps") and "compose-16x9" in r.output
    r = runner.invoke(app, ["compose", "trip"])
    assert r.exit_code == 0 and "[9:16] 2 clip(s)" in r.output and "[16:9] draft up to date" in r.output
    r = runner.invoke(app, ["export", "trip", "--platforms", "reels,youtube"])
    assert r.exit_code == 0, r.output
    assert "reels: " in r.output and "youtube: " in r.output and "shorts" not in r.output
    r = runner.invoke(app, ["export", "trip", "--platform", "shorts"])
    assert r.exit_code == 1 and "no selected platform takes 16:9" in r.output
    r = runner.invoke(app, ["export", "trip", "--platform", "shorts", "--aspect", "9:16"])
    assert r.exit_code == 0 and "shorts: " in r.output
    status = json.loads((root / "status/1/export.status.json").read_text())
    assert status["status"] == "ok"
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_cli_reel_formats.py tests/test_cli_reel.py -q`

Expected: FAIL (`2 failed, 4 passed`)

- [ ] **Step 4: Implement**

In `editz/cli_reel.py`, replace:

```python
analysis ones. Each stage records status/<reel>/<stage>.status.json (Plan 2a) and prints one line per output.
"""
```

with:

```python
analysis ones. Each stage records status/<reel>/<stage>.status.json (Plan 2a) and prints one line per output.
Plan 5: each stage works on every output format of the plan (its `aspect` and `formats`), or on the ones
`--aspects 9:16,16:9` (or `--aspect 16:9`) names; lines are prefixed with the format when there are several.
"""
```

Then replace:

```python
from editz.cli import ForceOpt, ProjectArg, _fail, _project, app
from editz.compose import ComposeError, run_compose
from editz.edit import SCHEMAS, EditError, Point, schema
from editz.export import ExportError, run_export
from editz.project import ProjectError
from editz.reel import ReelError
from editz.reframe import ReframeError, run_reframe
from editz.status import stage

ReelOpt = Annotated[int, typer.Option("--reel", min=1, help="Reel number (reels/<n>/).")]
ERRORS = (ReelError, ReframeError, ComposeError, ExportError, EditError, ProjectError)
```

with:

```python
from editz.aspects import AspectError, parse_aspects
from editz.cli import ForceOpt, ProjectArg, _fail, _project, app
from editz.compose import ComposeError, run_compose_all
from editz.edit import SCHEMAS, EditError, Point, schema
from editz.export import ExportError, run_export
from editz.project import ProjectError
from editz.reel import ReelError
from editz.reframe import ReframeError, run_reframe_all
from editz.status import stage

ReelOpt = Annotated[int, typer.Option("--reel", min=1, help="Reel number (reels/<n>/).")]
AspectsOpt = Annotated[str | None, typer.Option("--aspects", help="Comma list of output formats, e.g. 9:16,16:9 "
                                                "(default: every format of the plan).")]
AspectOpt = Annotated[str | None, typer.Option("--aspect", help="Just this output format, e.g. 16:9.")]
ERRORS = (ReelError, ReframeError, ComposeError, ExportError, EditError, ProjectError)


def parse_formats(aspects: str | None, aspect: str | None) -> list[str] | None:
    """--aspects a,b | --aspect a -> the formats to work on (None: every format of the plan)."""
    if aspects and aspect:
        raise typer.BadParameter("give --aspects or --aspect, not both")
    try:
        return parse_aspects(aspects or aspect) if (aspects or aspect) else None
    except AspectError as e:
        raise typer.BadParameter(str(e)) from e


def _tag(aspect: str, many: bool) -> str:
    return f"[{aspect}] " if many else ""
```

Then replace:

```python
def reframe(project_name: ProjectArg, reel: ReelOpt = 1, force: ForceOpt = False) -> None:
    """Stitched frames -> 9:16 clips steered by camera.json -> reels/<n>/reframe/."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "reframe", reel=reel) as run:
            clips = run_reframe(project, reel, cfg, force=force)
            if all(c.reused for c in clips):
                run.skip("every clip is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    for c in clips:
        how = "reused" if c.reused else (f"{c.commands} camera command(s)" if c.commands else "fixed view")
        typer.echo(f"{c.id}: {c.frames} frames @ {c.fps:g} fps ({how}) -> {c.file}")
```

with:

```python
def reframe(project_name: ProjectArg, reel: ReelOpt = 1, aspects: AspectsOpt = None, aspect: AspectOpt = None,
            force: ForceOpt = False) -> None:
    """Stitched frames -> clips steered by camera.json, per output format -> reels/<n>/reframe[-<format>]/."""
    formats = parse_formats(aspects, aspect)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "reframe", reel=reel) as run:
            done = run_reframe_all(project, reel, cfg, formats, force=force)
            if all(c.reused for clips in done.values() for c in clips):
                run.skip("every clip is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    many = len(done) > 1
    for fmt, clips in done.items():
        for c in clips:
            how = "reused" if c.reused else (f"{c.commands} camera command(s)" if c.commands else "fixed view")
            typer.echo(f"{_tag(fmt, many)}{c.id}: {c.frames} frames @ {c.fps:g} fps ({how}) -> {c.file}")
        capped = sum(c.capped for c in clips)
        if capped:
            typer.echo(f"  ! {fmt}: the horizontal field of view hit the 120-degree cap in {capped} frame(s); "
                       "those frames show less height than the plan's own format", err=True)
```

Then replace:

```python
    force: ForceOpt = False,
) -> None:
    """Reframed clips + speed ramps + look + text + music -> reels/<n>/compose/.../draft.mp4."""
    mode = parse_captions(captions)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "compose", reel=reel) as run:
            report = run_compose(project, reel, cfg, mode=mode, replace_text=replace_text, no_text=no_text,
                                 allow_off_beat=allow_off_beat, force=force)
            if report.get("cached"):
                run.skip("draft is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    beats = report["beats"]
    off = [c for c in beats["cuts"] if c["off_frames"] is None
           or abs(c["off_frames"]) > cfg.compose.beat_tolerance_frames]
    typer.echo(f"{len(report['clips'])} clip(s), {report['frames']} frames, {report['duration_s']:g} s @ "
```

with:

```python
    aspects: AspectsOpt = None,
    aspect: AspectOpt = None,
    force: ForceOpt = False,
) -> None:
    """Reframed clips + speed ramps + look + text + music -> reels/<n>/compose[-<format>]/.../draft.mp4."""
    mode = parse_captions(captions)
    formats = parse_formats(aspects, aspect)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "compose", reel=reel) as run:
            reports = run_compose_all(project, reel, cfg, formats, mode=mode, replace_text=replace_text,
                                      no_text=no_text, allow_off_beat=allow_off_beat, force=force)
            if all(r.get("cached") for r in reports.values()):
                run.skip("every draft is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    for fmt, report in reports.items():
        _compose_lines(report, cfg, _tag(fmt, len(reports) > 1))


def _compose_lines(report: dict, cfg, tag: str) -> None:
    beats = report["beats"]
    off = [c for c in beats["cuts"] if c["off_frames"] is None
           or abs(c["off_frames"]) > cfg.compose.beat_tolerance_frames]
    typer.echo(f"{tag}{len(report['clips'])} clip(s), {report['frames']} frames, {report['duration_s']:g} s @ "
```

Then replace:

```python
    typer.echo(f"{'draft up to date' if report.get('cached') else 'draft'}: {report['draft']}")
```

with:

```python
    for lost in report.get("framing", []):
        typer.echo(f"  ! {report['aspect']}: clip {lost['clip']}: subject #{lost['track']} ({lost['label']}) is "
                   f"out of frame in {lost['frames']} of {lost['shown']} frames (give camera.json overrides)",
                   err=True)
    typer.echo(f"{tag}{'draft up to date' if report.get('cached') else 'draft'}: {report['draft']}")
```

Then replace:

```python
                                                  "reels,shorts,tiktok).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Just this platform.")] = None,
    force: ForceOpt = False,
) -> None:
    """The draft -> reels/<n>/final/.../<platform>.mp4 + <platform>_silent.mp4 + audio_cue.txt."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "export", reel=reel) as run:
            result = run_export(project, reel, cfg, platforms=platforms, platform=platform, force=force)
```

with:

```python
                                                  "each format's own: reels,shorts,tiktok for 9:16, youtube for "
                                                  "16:9, feed for 4:5 and 1:1, master for the rest).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Just this platform.")] = None,
    aspects: AspectsOpt = None,
    aspect: AspectOpt = None,
    force: ForceOpt = False,
) -> None:
    """The drafts -> reels/<n>/final/.../<platform>[-<format>].mp4 + _silent twins + audio_cue.txt."""
    formats = parse_formats(aspects, aspect)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "export", reel=reel) as run:
            result = run_export(project, reel, cfg, platforms=platforms, platform=platform, force=force,
                                aspects=formats)
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_cli_reel_formats.py tests/test_cli_reel.py -q`

Expected: PASS (`6 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/cli_reel.py tests/test_cli_reel_formats.py
git commit -m "feat: --aspects/--aspect on reframe, compose and export"
```

---

### Task 11: Agents: plan, frame, check and approve every output format; `editz run --aspects`

**Files:**
- Modify: `editz/agents/cameraman.py`
- Modify: `editz/agents/context.py`
- Modify: `editz/agents/director.py`
- Modify: `editz/agents/orchestrator.py`
- Modify: `editz/agents/prompts/_common.md`
- Modify: `editz/agents/prompts/cameraman.md`
- Modify: `editz/agents/prompts/director.md`
- Modify: `editz/agents/prompts/qa.md`
- Modify: `editz/agents/qa.py`
- Modify: `editz/agents/review.py`
- Modify: `editz/agents/schemas.py`
- Modify: `editz/agents/tools.py`
- Modify: `editz/aspects.py`
- Modify: `editz/cli_agents.py`
- Modify: `editz/config.py`
- Create: `tests/test_agents_formats.py` (test)
- Create: `tests/test_agents_formats_resume.py` (test)
- Modify: `tests/test_agents_qa.py` (test)
- Modify: `tests/snapshots/agents/*.txt` (regenerated by a command, not by hand)

- [ ] **Step 1: Decisions**

- **Options and context.** `RunOptions.aspects` (`editz run --aspects`); `RunContext.aspects` (default
  `[output] default_aspect`), `outputs` (`select_outputs`), `platforms` (their union), `cap_s` (`shortest_cap`).
  Tools get the run's own format and its platforms (`ToolContext.aspect`): text previews at that format's size and
  zone; `stitched_view` takes an optional `aspect` (sized from the format, fov through `lens`).
- **Director.** `normalise` writes `aspect`/`formats` from the run; the task names the formats ("compose for the
  first; text and framing must work in the others").
- **Cameraman.** `ClipCamera.overrides`; the task lists the other formats; the check refuses overrides for formats
  the reel doesn't have and paths that lose a tracked subject in another format (`framing`, > 10% of the clip).
- **QA.** Every format's draft is sampled (`qa/frames-<slug>/`, labels `[16:9] t=...`), every format's automatic
  issues are included with `QAIssue.aspect` (captions, framing → Cameraman, **duration caps of that format's
  platforms**, review P5-QA-CAP). `frame_quotas`: equal shares, remainder to the main format, at least
  `[agents] qa_min_frames_per_format` (3) each or the stage fails before the call; the sampler raises its rate to
  reach the minimum (never above the draft's rate) and the actual sampled count is checked (review P5-Q1).
  qa.json records each format's draft fingerprint; `qa_current()` (used by `Pipeline.done`) requires every current
  draft; `restamp()` keeps the verdict for a look picked at checkpoint 2 (Plan 3's rule).
- **Orchestrator.** Engines reframe/compose every format; `done()` checks every format: reframe by its files, the
  format's size and the fingerprints reframe would compute; compose, QA, checkpoint 2 and export by
  `compose.compose_current` (the same fingerprint compose uses) for every format (review P5-RENDER-SIZE and the
  safe-zone advisory). Resizing one extra format, or changing its platform's safe zone, re-composes only that
  format and runs QA again while the main format's clips and draft are reused; a font catalog or `[placement]`
  change recomposes; an unchanged reel runs nothing. `sync_formats`
  applies a later `--aspects` to existing plans (the first format must stay; adding one reuses the others);
  `SAME_EDIT` stops a format addition from re-running the Colorist; send-backs name the format (review
  P5-QA-ASPECT); checkpoint 2 shows every format's draft and framing notes.

- [ ] **Step 2: Write the failing tests**

`test_agents_formats.py` covers the context, the Cameraman's override rule, QA's frame policy (budget, actual
samples, a too-short draft), a whole run in three formats with a lost file repaired, QA failing one format, a
missing format failing the run, adding a format on a later run, and a look picked at checkpoint 2.
`test_agents_formats_resume.py` holds the reviewer's repro tests (secondary duration cap, send-back aspect, a
resized secondary format) and the resume cases on real tiny renders: one extra format resized (only it is
re-composed), nothing changed (nothing runs), one of two extra formats resized (only that one), and a captioned
reel resumed after a safe-zone, font-catalog or `[placement]` change (or none).

Create `tests/test_agents_formats.py`:

```python
"""Plan 5: `editz run --aspects ...` with scripted agents: every format end to end, no subset success."""
import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, fake_engines, template
from media import needs_ffmpeg

from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline, StageFailed
from editz.agents.qa import static_issues
from editz.agents.runner import submit
from editz.config import OutputConfig
from editz.edit import load_plan
from editz.textpreview import TextError, libass_ffmpeg

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270"}
FORMATS = ["9:16", "16:9", "4:5"]


def _libass() -> bool:
    try:
        libass_ffmpeg(None)
        return True
    except TextError:
        return False


def _cfg(cfg):
    return cfg.model_copy(update={"output": OutputConfig(sizes=SIZES)})


def test_context_selects_platforms_per_format(tmp_path: Path):
    from agentfix import analysed_project, config
    project = analysed_project(tmp_path)
    ctx = context(project, _cfg(config(tmp_path)), None, platforms=None, aspects=FORMATS)
    assert ctx.aspects == FORMATS and ctx.outputs == {"9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"],
                                                      "4:5": ["feed"]}
    assert ctx.platforms == ["reels", "shorts", "tiktok", "youtube", "feed"] and ctx.cap_s == 140.0
    tools = ctx.tools(None)
    assert (tools.aspect, tools.platforms) == ("9:16", ["reels", "shorts", "tiktok"])
    landscape = context(project, _cfg(config(tmp_path)), None, platforms=None, aspects=["16:9", "9:16"])
    assert (landscape.tools(None).aspect, landscape.tools(None).platforms) == ("16:9", ["youtube"])


def test_qa_names_the_format_of_a_framing_or_caption_problem():
    report = {"captions": [{"text": "hi", "start_s": 1.0, "inside_safe_zone": False}],
              "framing": [{"clip": "a", "track": 2, "label": "kite", "frames": 9, "shown": 10, "first_t": 4.0,
                           "major": True}]}
    caption, lost = static_issues(report, "16:9")
    assert (caption.stage, caption.aspect) == ("compose", "16:9")
    assert (lost.stage, lost.clip, lost.aspect, lost.severity) == ("cameraman", "a", "16:9", "major")
    assert 'overrides["16:9"]' in lost.issue


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _export(project) -> dict:
    from editz import generations
    return json.loads((generations.current(project.root / "reels/1/final") / "export.json").read_text())


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_run_makes_every_format_and_repairs_only_a_lost_file(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)
    runner = agents(project, cfg)
    ctx = context(project, cfg, runner, platforms=None, aspects=FORMATS)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    plan = load_plan(project.root / "reels/1/plan.json")
    assert (plan.aspect, plan.formats) == ("9:16", ["16:9", "4:5"])
    assert all(plan.placed_in(c, f) is not None for c in plan.cues for f in FORMATS)
    for base in ("reframe", "reframe-16x9", "reframe-4x5", "compose", "compose-16x9", "compose-4x5"):
        assert (project.root / "reels/1" / base / "current.json").is_file(), base
    first = _export(project)
    assert first["aspects"] == FORMATS and first["outputs"] == {
        "9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"]}
    qa_call = next(c for c in runner.calls if c.agent == "qa")
    labels = [b.label for b in qa_call.content if hasattr(b, "label")]
    assert any(x.startswith("[16:9] t=") for x in labels) and any(x.startswith("[4:5] t=") for x in labels)
    page = (project.root / "review/reel-1.html").read_text()
    assert "Other formats" in page and "16:9" in page and "4:5" in page

    (Path(first["dir"]) / "youtube.mp4").unlink()  # one format's file lost
    idle = agents(project, cfg)
    Pipeline(context(project, cfg, idle, platforms=None, aspects=FORMATS), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert idle.calls == []
    second = _export(project)
    assert sorted(second["platforms"]) == sorted(first["platforms"])  # every requested format, again
    assert [k for k, e in second["platforms"].items() if not e.get("reused")] == ["youtube"]


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_qa_failing_one_format_redoes_it_and_a_missing_format_fails_the_run(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)

    def fail(call):
        return submit({"passed": False, "issues": [{"stage": "compose", "aspect": "16:9", "time_s": 1.0,
                                                    "issue": "the caption covers the rider in 16:9"}]})

    runner = agents(project, cfg, qa=[fail, lambda call: submit({"passed": True, "issues": []})])
    Pipeline(context(project, cfg, runner, platforms=None, aspects=["9:16", "16:9"]), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert [c.agent for c in runner.calls].count("qa") == 2
    assert _export(project)["aspects"] == ["9:16", "16:9"]

    other, cfg2 = copy_template(built, tmp_path / "other")
    cfg2 = _cfg(cfg2)
    engines = fake_engines(tmp_path / "other")
    from editz.compose import run_compose
    engines.compose = lambda p, n, c, mode, replace: run_compose(p, n, c, mode=mode, replace_text=replace)  # main only
    with pytest.raises(StageFailed, match=r"no 16:9 draft"):
        Pipeline(context(other, cfg2, agents(other, cfg2), platforms=None, aspects=["9:16", "16:9"]),
                 ScriptedConsole([]), engines).run()
    assert not (other.root / "reels/1/final").exists()


def test_qa_frame_quotas():
    from editz.agents.qa import QABudget, frame_quotas
    assert frame_quotas(["9:16", "16:9", "4:5"], "9:16", 11, 3) == {"9:16": 5, "16:9": 3, "4:5": 3}
    assert frame_quotas(["9:16", "16:9"], "16:9", 6, 3) == {"9:16": 3, "16:9": 3}  # exactly the minimum
    with pytest.raises(QABudget, match=r"at least 3 frames per format: 15 images for 5 formats .* max_images is 4; "
                                       r"raise it or use fewer --aspects"):
        frame_quotas(["9:16", "16:9", "4:5", "1:1", "4:3"], "9:16", 4, 3)


def _qa_on(tmp_path: Path, monkeypatch, seconds: float, fps: float, max_images: int, minimum: int,
           formats=("9:16",)):
    """run_qa on real synthetic drafts, with a stand-in agent call that records the images it was shown."""
    import subprocess
    from types import SimpleNamespace

    from editz.agents import qa
    from editz.agents.schemas import QAOutput
    from editz.config import Config
    from editz.project import Project
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=s=64x64:r=10:d={seconds}", "-c:v", "libx264", "-y", str(tmp_path / "draft.mp4")],
                   check=True)
    report = {"duration_s": seconds, "fps": 10, "size": [64, 64], "fingerprint": "d1", "clips": [], "captions": [],
              "beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}}
    monkeypatch.setattr(qa, "load_draft", lambda *a: (tmp_path, report))
    cfg = Config()
    cfg.agents.qa_fps, cfg.agents.qa.max_images, cfg.agents.qa_min_frames_per_format = fps, max_images, minimum
    plan = SimpleNamespace(aspect=formats[0], formats=list(formats[1:]), outputs=lambda: list(formats), clips=[],
                           cues=[], look=None, music=SimpleNamespace(model_dump=lambda **k: {}))
    seen = []
    def shown(*a, **k):  # the request (Plan 3's ctx.request, or Plan 4's ctx.bound): content is the 5th argument
        seen.extend(b.label for b in a[4] if hasattr(b, "label"))
        return None, None

    ctx = SimpleNamespace(project=Project(tmp_path, None), cfg=cfg, agent=lambda _: cfg.agents.qa,
                          request=shown, bound=shown, call=lambda _: QAOutput(passed=True, issues=[]))
    return qa.run_qa(ctx, 1, plan), seen


@needs_ffmpeg
def test_qa_samples_the_minimum_even_at_a_low_rate(tmp_path: Path, monkeypatch):
    """P5-Q1: a 4 s draft at qa_fps 0.25 gave 1 frame; the sampler now reaches the minimum within the quota."""
    out, seen = _qa_on(tmp_path, monkeypatch, 4.0, 0.25, 3, 3)
    assert out.passed and len(seen) == 3
    _, seen = _qa_on(tmp_path, monkeypatch, 4.0, 0.25, 6, 3, formats=("9:16", "16:9"))
    assert [x.split()[0] for x in seen].count("[16:9]") == 3 == [x.split()[0] for x in seen].count("[9:16]")


@needs_ffmpeg
def test_qa_refuses_a_draft_too_short_to_sample(tmp_path: Path, monkeypatch):
    from editz.agents.qa import QABudget
    with pytest.raises(QABudget, match=r"only \d frame\(s\) could be sampled from the 9:16 draft \(0.3s\)"):
        _qa_on(tmp_path, monkeypatch, 0.3, 2.0, 12, 5)


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_adding_a_format_on_a_later_run_redoes_qa_for_every_draft(tmp_path: Path, built: Path):
    from editz import generations
    from editz.agents.qa import qa_current
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)
    first = agents(project, cfg)
    Pipeline(context(project, cfg, first, platforms=None, aspects=["9:16", "16:9"]), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    drafts = {b: generations.current(project.root / "reels/1" / b) for b in ("compose", "compose-16x9")}
    later = agents(project, cfg)
    console = ScriptedConsole([])
    ctx = context(project, cfg, later, platforms=None, aspects=FORMATS)
    Pipeline(ctx, console, fake_engines(tmp_path)).run()
    assert [c.agent for c in later.calls] == ["qa"]  # no new edit, framing or look: only QA, over all three drafts
    assert any("formats now 9:16, 16:9, 4:5" in s for s in console.said)
    assert {b: generations.current(project.root / "reels/1" / b) for b in drafts} == drafts  # reused
    qa_json = json.loads((project.root / "reels/1/qa.json").read_text())
    assert sorted(qa_json["drafts"]) == ["16:9", "4:5", "9:16"]
    assert qa_current(ctx, 1, load_plan(project.root / "reels/1/plan.json"))
    assert _export(project)["aspects"] == FORMATS
    with pytest.raises(StageFailed, match="composed for 9:16; --aspects must start with it"):
        Pipeline(context(project, cfg, agents(project, cfg), platforms=None, aspects=["16:9", "9:16"]),
                 ScriptedConsole([]), fake_engines(tmp_path)).run()


@needs_ffmpeg
def test_cameraman_must_override_a_format_that_loses_the_subject(tmp_path: Path, built: Path):
    """The tracked subject sits at yaw 0. Looking at yaw 33 keeps it in 9:16 (+-35 degrees wide) but not in a 1:2
    format (+-31.9): the shared path is refused until the clip gives 1:2 its own keyframes."""
    from agentfix import director_plan, fake_stitch, fake_track
    from media import SID

    from editz.agents.cameraman import ClipTrack, run_cameraman
    from editz.agents.runner import FakeRunner, FakeStep
    from editz.agents.stills import StitchedClip
    from editz.edit import ReelPlan
    from editz.stitch import StitchJob, StitchParams
    from editz.track import stitched_input

    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps({**director_plan(project, cfg), "formats": ["1:2"]}))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched, tracks = {}, {}
    for c, r in zip(plan.clips, results):
        stitched[c.id] = StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
        tf, path = fake_track()(project, stitched_input(project, r["key"]), cfg, c.in_s, c.out_s)
        tracks[c.id] = ClipTrack(tf, str(path.relative_to(project.root)))
    shared = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 33.0, "pitch": 0.0}]} for c in plan.clips]}
    fixed = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 33.0, "pitch": 0.0}],
                        "overrides": {"1:2": [{"t": c.in_s, "yaw": 0.0, "pitch": 0.0}]}} for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [
        FakeStep("stitched_view", {"clip": "a", "t": plan.clips[0].in_s, "yaw": 33.0, "pitch": 0.0, "aspect": "1:2"}),
        FakeStep("submit_result", shared), FakeStep("submit_result", fixed)]]})
    camera = run_cameraman(context(project, cfg, runner, platforms=None, aspects=["9:16", "1:2"]), 1, plan,
                           stitched, tracks, {}, [])
    view = runner.results[0][0].images[0]
    assert view.label.endswith("in 1:2") and view.path.is_file()  # the view tool rendered the 1:2 frame
    rejected = runner.results[0][1].text
    assert runner.results[0][1].is_error and 'leaves the 1:2 frame' in rejected and 'overrides["1:2"]' in rejected
    assert [k.yaw for k in camera.clips["a"].overrides["1:2"]] == [0.0]
    assert any("also in 1:2" in b for b in runner.calls[0].content if isinstance(b, str))


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_a_look_chosen_at_checkpoint_2_keeps_the_qa_verdict(tmp_path: Path, built: Path):
    """Re-composing for the look the person picked re-ties qa.json to the new drafts; a later run calls no agent."""
    project, cfg = copy_template(built, tmp_path)
    cfg = _cfg(cfg)
    runner = agents(project, cfg)
    Pipeline(context(project, cfg, runner, auto=False, platforms=None, aspects=["9:16", "16:9"]),
             ScriptedConsole(["a", "2", "a"]), fake_engines(tmp_path)).run()
    assert load_plan(project.root / "reels/1/plan.json").look == "flat-test"
    idle = agents(project, cfg)
    Pipeline(context(project, cfg, idle, platforms=None, aspects=["9:16", "16:9"]), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert idle.calls == []
```

Create `tests/test_agents_formats_resume.py`:

```python
"""Multi-format QA and resume: the reviewer's regressions (P5-QA-CAP, P5-QA-ASPECT, P5-RENDER-SIZE, the safe-zone
advisory) and the resume cases on real tiny renders."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from media import SID, new_project
from reelfix import camera_dict, plan_dict, write_reel

from editz.agents import qa
from editz.agents.checkpoints import ScriptedConsole
from editz.agents.context import RunContext, RunOptions
from editz.agents.orchestrator import Pipeline
from editz.agents.schemas import QAIssue, QAOutput
from editz.compose import compose_base, load_draft, plan_digest
from editz.config import Config, OutputConfig
from editz.edit import load_camera, load_plan
from editz.export import entry_fingerprint, video_filter
from editz.fsutil import write_json
from editz.project import Project
from editz.reel import ClipInput
from editz.reframe import fingerprint, reframe_base
from editz.status import stage


def test_secondary_platform_duration_failure_prevents_qa_pass(tmp_path, monkeypatch):
    """150 s is valid for existing 9:16 reels, but an added 4:5 feed output allows only 140 s."""
    reports = {
        fmt: {"duration_s": 150.0, "fps": 30, "size": [216, 384 if fmt == "9:16" else 270],
              "fingerprint": fmt, "clips": [], "captions": [], "beats": {"ok": True, "cuts": []},
              "fits": {name: fits}, "music": {}}
        for fmt, name, fits in [("9:16", "reels", True), ("4:5", "feed", False)]
    }
    monkeypatch.setattr(qa, "load_draft", lambda p, n, fmt: (tmp_path, reports[fmt]))
    monkeypatch.setattr(qa, "sample_video", lambda *a: [(i, tmp_path / f"{i}.png") for i in range(3)])
    cfg = Config()
    assert cfg.platforms["feed"].max_duration_s == 140
    plan = SimpleNamespace(aspect="9:16", outputs=lambda: ["9:16", "4:5"], clips=[], cues=[], look=None,
                           music=SimpleNamespace(model_dump=lambda **kw: {}))
    ctx = SimpleNamespace(project=Project(tmp_path, None), cfg=cfg, agent=lambda _: cfg.agents.qa,
                          request=lambda *a, **kw: None, bound=lambda *a, **kw: (None, None), call=lambda _: QAOutput(passed=True, issues=[]))
    result = qa.run_qa(ctx, 1, plan)
    assert not result.passed, f"QA accepted secondary-format report with fits.feed=False: {result}"
    assert any(i.stage == "director" and i.aspect == "4:5" and "feed" in i.issue for i in result.issues)


def make_pipeline(tmp_path, cfg):
    project = new_project(tmp_path)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "frames": [0, 60]}], formats=["16:9"]),
               camera_dict({"a": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]}))
    ctx = RunContext.create(project, cfg, RunOptions(auto=True, aspects=["9:16", "16:9"]), None)
    return Pipeline(ctx, ScriptedConsole([]))


def test_qa_sendback_preserves_structured_aspect(tmp_path, monkeypatch):
    p = make_pipeline(tmp_path, Config())
    result = QAOutput(passed=False, issues=[QAIssue(stage="cameraman", aspect="16:9", clip="a",
                                                   issue="the rider is clipped on the right")])
    monkeypatch.setattr(qa, "run_qa", lambda *a: result)
    target, text = p.stage_qa(1, None)
    assert target == "cameraman"
    assert "16:9" in text, f"Format lost before Cameraman receives feedback: {text!r}"


def generation(base, meta_name, meta, media_name):
    gen = base / "gen-1"
    gen.mkdir(parents=True)
    write_json(gen / meta_name, meta)
    (gen / media_name).write_bytes(b"nonempty synthetic media marker")
    write_json(base / "current.json", {"generation": "gen-1"})


def test_secondary_output_size_change_invalidates_render_and_qa(tmp_path):
    old_cfg = Config(output=OutputConfig(sizes={"9:16": "216x384", "16:9": "384x216"}))
    new_cfg = Config(output=OutputConfig(sizes={"9:16": "216x384", "16:9": "768x432"}))
    p = make_pipeline(tmp_path, new_cfg)
    plan = load_plan(p.project.root / "reels/1/plan.json")
    camera = load_camera(p.project.root / "reels/1/camera.json")
    inp = ClipInput(plan.clips[0], "00000000000000aa", "video", 10.0, 0, 60, (),
                    tmp_path / "stitched.mp4", 0, {}, "same-source-stamp")
    reports = {}
    for fmt in plan.outputs():
        w, h = old_cfg.output.size(fmt)
        old_fp = fingerprint(inp, camera.clips["a"], old_cfg.reframe, (w, h))
        generation(reframe_base(p.project, 1, fmt), "meta.json",
                   {"width": w, "height": h, "clips": {"a": {"file": "a.mp4", "fingerprint": old_fp}}},
                   "a.mp4")
        reports[fmt] = {"fingerprint": "old-draft-" + fmt, "plan_digest": plan_digest(plan),
                        "size": [w, h], "duration_s": 6.0, "music": {"track_id": "click", "start_s": 0.0}}
        generation(compose_base(p.project, 1, fmt), "compose.json", reports[fmt], "draft.mp4")
    write_json(p.project.root / "reels/1/qa.json", {"passed": True, "issues": [], "notes": "",
               "drafts": {fmt: report["fingerprint"] for fmt, report in reports.items()}})
    for name in ("reframe", "compose", "qa"):
        with stage(p.project.root, name, 1):
            pass
    # The export sees the new target size, while its source draft remains the old 384x216 one.
    assert entry_fingerprint(old_cfg, "youtube", "16:9", reports["16:9"]) != entry_fingerprint(
        new_cfg, "youtube", "16:9", reports["16:9"])
    assert fingerprint(inp, camera.clips["a"], new_cfg.reframe, new_cfg.output.size("16:9")) != fingerprint(
        inp, camera.clips["a"], old_cfg.reframe, old_cfg.output.size("16:9"))
    assert "scale=768:432" in video_filter((384, 216), 30, new_cfg.platforms["youtube"], (768, 432))
    actual = {name: p.done(1, name) for name in ("reframe", "compose", "qa")}
    # Invalidating reframe is sufficient: reel() then runs the dependent stages. The current code skips all 3.
    assert actual["reframe"] is False, actual


# ---- P5-RENDER-SIZE on a real (tiny) render: resuming after one format's size changed --------------------------


def _resume(tmp_path, monkeypatch, formats, sizes):
    """Pipeline.reel on an already drafted reel (stitch/agent stages count as done), with compose recorded."""
    from test_export_formats import _drafted

    from editz.compose import run_compose_all
    project, cfg = _drafted(tmp_path, formats)
    opts = RunOptions(auto=True, aspects=["9:16", *formats])
    first = Pipeline(RunContext.create(project, cfg, opts, None), ScriptedConsole([]))
    for name in ("reframe", "compose", "qa", "checkpoint-2", "export"):
        with stage(project.root, name, 1):
            pass
    write_json(qa.qa_path(first.ctx, 1), {"passed": True, "issues": [], "notes": "", "drafts": {
        fmt: load_draft(project, 1, fmt)[1]["fingerprint"] for fmt in opts.aspects}})
    from editz.export import run_export
    run_export(project, 1, cfg)
    drafts = {fmt: load_draft(project, 1, fmt)[0] for fmt in opts.aspects}
    now = cfg.model_copy(update={"output": OutputConfig(sizes=sizes)}) if sizes else cfg
    pipeline = Pipeline(RunContext.create(project, now, opts, None), ScriptedConsole([]))
    checks = pipeline.done
    monkeypatch.setattr(pipeline, "done", lambda n, name: checks(n, name) if name in {
        "reframe", "compose", "qa", "export"} else True)
    invoked = []

    def compose(p, n, c, mode, replace):
        invoked.append("compose")
        return run_compose_all(p, n, c, mode=mode, replace_text=replace)

    pipeline.engines.compose = compose
    monkeypatch.setattr(pipeline, "stage_qa", lambda n, feedback: invoked.append("qa"))
    monkeypatch.setattr(pipeline, "stage_checkpoint_2", lambda n, feedback: None)
    pipeline.reel(1)
    return project, drafts, invoked


def test_secondary_resize_reuses_primary_but_recomposes_secondary(tmp_path, monkeypatch):
    from test_export_formats import SIZES
    project, drafts, invoked = _resume(tmp_path, monkeypatch, ["16:9"], {**SIZES, "16:9": "768x432"})
    assert invoked == ["compose", "qa"]
    assert load_draft(project, 1, "16:9")[1]["size"] == [768, 432]
    assert load_draft(project, 1, "9:16")[0] == drafts["9:16"]  # the main format's draft is reused


def test_an_unchanged_reel_runs_nothing_again(tmp_path, monkeypatch):
    _, _, invoked = _resume(tmp_path, monkeypatch, ["16:9"], None)
    assert invoked == []


def test_only_the_resized_one_of_two_extra_formats_is_redone(tmp_path, monkeypatch):
    from test_export_formats import SIZES
    project, drafts, invoked = _resume(tmp_path, monkeypatch, ["16:9", "4:5"], {**SIZES, "4:5": "432x540"})
    assert invoked == ["compose", "qa"]
    assert load_draft(project, 1, "4:5")[1]["size"] == [432, 540]
    assert {f: load_draft(project, 1, f)[0] for f in ("9:16", "16:9")} == {f: drafts[f] for f in ("9:16", "16:9")}


# ---- one fingerprint for compose and for resume (advisory: a changed safe zone after a captioned draft) -------


@pytest.mark.libass
@pytest.mark.parametrize("change", ["zone", "fonts", "placement", "none"])
def test_resume_redoes_compose_exactly_when_compose_would(tmp_path, monkeypatch, change):
    """A resumed run asks compose's own fingerprint (compose.compose_current): a new 16:9 safe zone moves the
    caption inside it, a font catalog or [placement] change recomposes, and an unchanged config reuses all."""
    from fontfix import make_font
    from test_compose_formats import _libass, cfg_for, reel

    from editz.compose import run_compose_all
    from editz.fonts import add_font
    from editz.platforms import safe_rect, safe_zone_for
    from editz.reframe import run_reframe_all
    binary = _libass()
    if binary is None:
        pytest.skip("requires real libass for captioned-media verification")
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    cfg = cfg_for(tmp_path)
    cfg.text.ffmpeg = Path(binary)
    cfg.placement.mode = "bottom"
    project = reel(tmp_path, ["16:9"], cues=[{"role": "caption", "text": "WATCH THIS", "start_s": 0.0, "end_s": 4.0}],
                   fonts={"display": "Test Body", "body": "Test Body"}, styles={"caption": {"font": "body", "size": 100}})
    run_reframe_all(project, 1, cfg)
    first = run_compose_all(project, 1, cfg)
    for name in ("reframe", "compose", "qa"):
        with stage(project.root, name, 1):
            pass
    write_json(project.root / "reels/1/qa.json", {"passed": True, "issues": [], "notes": "", "drafts": {
        fmt: report["fingerprint"] for fmt, report in first.items()}})
    changed = cfg.model_copy(deep=True)
    if change == "zone":
        changed.platforms["youtube"].safe_zone.bottom = 0.4
        rect = safe_rect(safe_zone_for(changed, ["youtube"], "16:9"), *changed.output.size("16:9"))
        assert not rect.contains(*first["16:9"]["captions"][0]["box"])  # the old box breaks the new zone
    elif change == "fonts":
        add_font(root, make_font(tmp_path / "X.ttf", family="Test Extra", advance=450), ["calm"], ["body"])
    elif change == "placement":
        changed.placement.rows = 5
    pipeline = Pipeline(RunContext.create(project, changed, RunOptions(auto=True, aspects=["9:16", "16:9"]), None),
                        ScriptedConsole([]))
    checks = pipeline.done
    monkeypatch.setattr(pipeline, "done", lambda n, name: checks(n, name) if name in {
        "reframe", "compose", "qa", "export"} else True)
    invoked = []

    def compose(p, n, c, mode, replace):
        invoked.append("compose")
        return run_compose_all(p, n, c, mode=mode, replace_text=replace)

    pipeline.engines.compose = compose
    monkeypatch.setattr(pipeline, "stage_qa", lambda n, feedback: invoked.append("qa"))
    monkeypatch.setattr(pipeline, "stage_checkpoint_2", lambda n, feedback: None)
    pipeline.reel(1)
    resumed = load_draft(project, 1, "16:9")[1]
    if change == "none":
        assert invoked == [] and resumed["fingerprint"] == first["16:9"]["fingerprint"]
        return
    assert invoked == ["compose", "qa"]
    again = run_compose_all(project, 1, changed)
    assert all(r.get("cached") for r in again.values())  # the resumed drafts are what compose makes now
    if change == "zone":
        assert rect.contains(*resumed["captions"][0]["box"])
        assert load_draft(project, 1, "9:16")[1]["fingerprint"] == first["9:16"]["fingerprint"]  # 9:16 untouched
```

In `tests/test_agents_qa.py`, replace:

```python
    monkeypatch.setattr(qa, "load_draft", lambda project, reel: (tmp_path, report))
    monkeypatch.setattr(qa, "sample_video", lambda *a, **k: [])
```

with:

```python
    monkeypatch.setattr(qa, "load_draft", lambda project, reel, aspect=None: (tmp_path, report))
    monkeypatch.setattr(qa, "sample_video", lambda *a, **k: [(t, tmp_path / "f.jpg") for t in (1.0, 2.0, 3.0)])
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_agents_formats.py tests/test_agents_formats_resume.py tests/test_agents_qa.py tests/test_agents_prompting.py -q`

Expected: FAIL (`TypeError: RunOptions.__init__() got an unexpected keyword argument 'aspects'`)

- [ ] **Step 4: Implement**

The prompt changes are text only; the snapshot files are regenerated by the command after the edits.

In `editz/agents/cameraman.py`, replace:

```python
measured_on, stabilization and track fields from the stitched entry and its track file."""
```

with:

```python
measured_on, stabilization and track fields from the stitched entry and its track file.

Output formats (Plan 5): one path frames every format of the reel (editz.camera.lens adapts it). The check
refuses a path that loses a tracked subject in another format for more than framing.LOST_LIMIT of a clip
(editz.framing) until the clip gives that format `overrides` keyframes."""
```

Then replace:

```python
from editz.reel import reel_dir
from editz.track import TrackFile

HELP = "Submit one camera path per clip: {clips: [{clip, keyframes, smoothing_s, subjects, reason}], notes}."
```

with:

```python
from editz.framing import LOST_LIMIT, lost_subjects
from editz.reel import reel_dir
from editz.track import TrackFile

HELP = ("Submit one camera path per clip: {clips: [{clip, keyframes, smoothing_s, subjects, overrides, reason}], "
        "notes}.")
```

Then replace:

```python
    tctx = ctx.tools(budget)
    out_dir = reel_dir(ctx.project, reel) / "stills" / "camera"
```

with:

```python
    tctx = ctx.tools(budget)
    tctx.aspect = plan.aspect  # stitched_view's default format: the one this reel is composed for
    out_dir = reel_dir(ctx.project, reel) / "stills" / "camera"
```

Then replace:

```python
    content = [task(f"Frame the {len(plan.clips)} clips of reel {reel}. Each clip has an equirect overview of its "
                    "stitched frames at mid-clip."), untrusted("clips", clips_data)]
```

with:

```python
    formats = plan.outputs()
    others = (f" The reel is made in {plan.aspect} (frame for it) and also in {', '.join(formats[1:])}: editz adapts "
              "your path to them; check them with stitched_view and give `overrides` only for a format that "
              "loses the subject.") if len(formats) > 1 else ""
    content = [task(f"Frame the {len(plan.clips)} clips of reel {reel}. Each clip has an equirect overview of its "
                    "stitched frames at mid-clip." + others), untrusted("clips", clips_data)]
```

Then replace:

```python
                          track=tr.rel if tr else None, subjects=x.subjects if tr else None)
```

with:

```python
                          track=tr.rel if tr else None, subjects=x.subjects if tr else None,
                          overrides=x.overrides)
```

Then replace:

```python
            try:  # the exact model that gets saved: its own rules (increasing t, ...) are the agent's to fix
                make_path(x)
            except ValidationError as e:
                errors += [f"clip {c.id}: {m}" for m in errors_of(e)]
```

with:

```python
            if extra := sorted(set(x.overrides) - set(formats[1:])):
                errors.append(f"clip {c.id}: overrides {extra} are not other formats of this reel ({formats[1:]})")
            try:  # the exact model that gets saved: its own rules (increasing t, ...) are the agent's to fix
                path = make_path(x)
            except ValidationError as e:
                errors += [f"clip {c.id}: {m}" for m in errors_of(e)]
                continue
            if c.id in tracks and len(formats) > 1:
                sc = stitched[c.id]
                tr = tracks[c.id].file
                chosen = [t for t in tr.tracks if path.subjects is None or t.id in path.subjects]
                times = [(sc.f0 + k) / sc.fps for k in range(sc.f1 - sc.f0)]
                for fmt in formats[1:]:
                    errors += [lost.message() for lost in lost_subjects(
                        c.id, path, chosen, tr.fps, times, sc.fps, plan.aspect, ctx.cfg.output.size(plan.aspect), fmt,
                        ctx.cfg.output.size(fmt), ctx.cfg.reframe.angle_step) if lost.share > LOST_LIMIT]
```

Then replace:

```python
    tools = [stitched_view_tool(tctx, stitched), track_query_tool(tctx, {k: v.file for k, v in tracks.items()})]
```

with:

```python
    tools = [stitched_view_tool(tctx, stitched, formats), track_query_tool(tctx, {k: v.file for k, v in tracks.items()})]
```

In `editz/agents/context.py`, replace:

```python
from editz.platforms import PlatformError, select_platforms
```

with:

```python
from editz.platforms import PlatformError, select_outputs, shortest_cap
```

Then replace:

```python
    music: str | None = None
    platforms: str | None = None
    platform: str | None = None


@dataclass
```

with:

```python
    music: str | None = None
    platforms: str | None = None
    platform: str | None = None
    aspects: list[str] = field(default_factory=list)  # output formats, first = the one composed for (Plan 5)


@dataclass
```

Then replace:

```python
    platforms: list[str] = field(default_factory=list)
```

with:

```python
    platforms: list[str] = field(default_factory=list)  # every selected platform, in order
    aspects: list[str] = field(default_factory=list)  # --aspects, else [output] default_aspect
    outputs: dict[str, list[str]] = field(default_factory=dict)  # format -> its platforms
```

Then replace:

```python
            ctx.platforms = select_platforms(cfg, opts.platforms, opts.platform)
```

with:

```python
            ctx.aspects = list(opts.aspects) or [cfg.output.default_aspect]
            ctx.outputs = select_outputs(cfg, ctx.aspects, opts.platforms, opts.platform)
            ctx.platforms = list(dict.fromkeys(n for names in ctx.outputs.values() for n in names))
```

Then replace:

```python
        """The shortest duration cap among the selected platforms."""
        return min(self.cfg.platforms[n].max_duration_s for n in self.platforms)
```

with:

```python
        """The shortest duration cap among the selected (format, platform) pairs."""
        return shortest_cap(self.cfg, self.outputs) if self.outputs else min(
            self.cfg.platforms[n].max_duration_s for n in self.platforms)
```

Then replace:

```python
        return ToolContext(self.project, self.cfg, self.run_dir / "tools" / f"{self._tool_sets:03d}", budget,
                           list(self.platforms))
```

with:

```python
        main = self.aspects[0] if self.aspects else self.cfg.output.default_aspect
        return ToolContext(self.project, self.cfg, self.run_dir / "tools" / f"{self._tool_sets:03d}", budget,
                           list(self.outputs.get(main, self.platforms)), main)
```

In `editz/agents/director.py`, replace:

```python
        update = {"reel": reel, "look": None, "platforms": [], "platform": None, "placement": None,
```

with:

```python
        aspects = self.ctx.aspects or [self.ctx.cfg.output.default_aspect]
        update = {"reel": reel, "look": None, "platforms": [], "platform": None, "placement": None,
                  "aspect": aspects[0], "formats": list(aspects[1:]),
```

Then replace:

```python
        f"of {', '.join(ctx.platforms)}). Output frame rate 30. The hook must be over by "
```

with:

```python
        f"of {', '.join(ctx.platforms)}). Output frame rate 30. Output formats: "
        f"{', '.join(ctx.aspects or [ctx.cfg.output.default_aspect])} (the first is the one you compose for; text and "
        "framing must also work in the others). The hook must be over by "
```

In `editz/agents/orchestrator.py`, replace:

```python
from editz.compose import ComposeError, PlanProblem, load_draft, plan_digest, run_compose
```

with:

```python
from editz.aspects import fit_long
from editz.camera import lens, path_for
from editz.compose import ComposeError, PlanProblem, compose_current, load_draft, plan_digest, run_compose_all
```

Then replace:

```python
from editz.platforms import PlatformError, safe_zone_for
from editz.preview import PreviewError
from editz.probe import ProbeError, load_probe, run_probe
from editz.project import Project, ProjectError
from editz.proxy import ProxyError, run_proxy
from editz.raster import RasterError
from editz.reel import ReelError, camera_path, plan_path, reel_dir, resolve_clip
from editz.reframe import ReframeError, load_reframed, run_reframe
```

with:

```python
from editz.platforms import PlatformError, safe_zone_for, select_outputs
from editz.preview import PreviewError
from editz.probe import ProbeError, load_probe, run_probe
from editz.project import Project, ProjectError
from editz.proxy import ProxyError, run_proxy
from editz.raster import RasterError
from editz.reel import ReelError, camera_path, load_reel, plan_path, reel_dir, resolve_clip, resolve_reel
from editz.reframe import ReframeError, load_reframed, run_reframe_all
from editz.reframe import fingerprint as reframe_fingerprint
```

Then replace:

```python
from editz.vision import VisionMissing

PROJECT_STAGES = ("probe", "telemetry", "proxy", "candidates", "scout", "director", "checkpoint-1")
REEL_STAGES = ("colorist-base", "stitch-frames", "track", "cameraman", "reframe", "colorist-look", "compose", "qa",
```

with:

```python
from editz.vision import VisionMissing

SAME_EDIT = object()  # a stage result: the edit itself didn't change (Plan 5: only a new output format was made)
PROJECT_STAGES = ("probe", "telemetry", "proxy", "candidates", "scout", "director", "checkpoint-1")
REEL_STAGES = ("colorist-base", "stitch-frames", "track", "cameraman", "reframe", "colorist-look", "compose", "qa",
```

Then replace:

```python
    reframe: Callable = lambda p, n, c: run_reframe(p, n, c)
    compose: Callable = lambda p, n, c, mode, replace: run_compose(p, n, c, mode=mode, replace_text=replace)
```

with:

```python
    reframe: Callable = lambda p, n, c: run_reframe_all(p, n, c)  # every output format of the plan (Plan 5)
    compose: Callable = lambda p, n, c, mode, replace: run_compose_all(p, n, c, mode=mode, replace_text=replace)
```

Then replace:

```python
        done = []
        for r in reels:
            self.reel(r, rerun=r in todo or r in pending)
            done.append(r)
        return done
```

with:

```python
        self.sync_formats(reels)
        done = []
        for r in reels:
            self.reel(r, rerun=r in todo or r in pending)
            done.append(r)
        return done

    def sync_formats(self, reels: list[int]) -> None:
        """`--aspects` on a later run (Plan 5): an existing plan takes the run's formats, so a format can be added
        or dropped without redoing the edit (the formats it already has are reused by their own fingerprints).
        Its own format can't change here: that is a new edit (`--from director`). Without --aspects, a plan
        keeps the formats it has."""
        if not self.opts.aspects:
            return
        want = list(self.ctx.aspects)
        for r in reels:
            plan = self.guard("director", r, lambda r=r: self.plan(r))
            if plan.outputs() == want:
                continue
            if plan.aspect != want[0]:
                raise StageFailed("director", r, EditError(
                    f"reel {r} is composed for {plan.aspect}; --aspects must start with it (or redo the edit with "
                    "--from director)"))
            self.save_plan(plan.model_copy(update={"formats": want[1:]}))
            self.log(formats=r, aspects=want)
            self.console.say(f"  ~ reel {r}: formats now {', '.join(want)}")
```

Then replace:

```python
        still = proxy_still(self.project, first.source, first.in_s, yaw, pitch, out.with_name("hook-still.png"),
                            fov=70, size=(540, 960))
        try:
            catalog = load_font_catalog(fonts_root(self.cfg))
            spec = TextSpec("hook", hooks[0].text, find_family(catalog, plan.fonts.display), position="middle")
            text_preview(still, out, [spec], self.cfg, fonts_root(self.cfg),
                         safe_zone_for(self.cfg, self.ctx.platforms), self.ctx.platforms, size=(540, 960))
```

with:

```python
        size = fit_long(self.cfg.output.size(plan.aspect), 960)  # 540x960 for 9:16
        names = select_outputs(self.cfg, plan.outputs(), self.opts.platforms, self.opts.platform)[plan.aspect]
        still = proxy_still(self.project, first.source, first.in_s, yaw, pitch, out.with_name("hook-still.png"),
                            fov=lens(70, *size).h_fov, size=size)
        try:
            catalog = load_font_catalog(fonts_root(self.cfg))
            spec = TextSpec("hook", hooks[0].text, find_family(catalog, plan.fonts.display), position="middle")
            text_preview(still, out, [spec], self.cfg, fonts_root(self.cfg),
                         safe_zone_for(self.cfg, names, plan.aspect), names, size=size, aspect=plan.aspect)
```

Then replace:

```python
            jump = getattr(self, "stage_" + name.replace("-", "_"))(n, feedback.pop(name, None))
            ran = True
```

with:

```python
            jump = getattr(self, "stage_" + name.replace("-", "_"))(n, feedback.pop(name, None))
            if jump is SAME_EDIT:  # only new output formats were made: later stages still check their own state
                i += 1
                continue
            ran = True
```

Then replace:

```python
            if name == "reframe":
                gen, meta = load_reframed(self.project, n)
                return set(meta["clips"]) == ids and all(_nonempty(gen / m["file"]) for m in meta["clips"].values())
            if name == "colorist-look":
                if plan.look is None:
                    return False
                return _nonempty(cube_path(luts_root(self.cfg), plan.look))  # verifies the library entry too
            if name in ("compose", "qa", "checkpoint-2", "export"):
                gen, report = load_draft(self.project, n)
                if not _nonempty(gen / "draft.mp4") or report.get("plan_digest") != plan_digest(plan):
                    return False  # no draft, or one made from another plan
            if name == "qa":
                return QAOutput.model_validate_json(qa.qa_path(self.ctx, n).read_bytes()) is not None
            if name == "export":
                return export_current(self.project, n, self.cfg, self.opts.platforms, self.opts.platform) is not None
        except (EditError, ReframeError, ComposeError, ReelError, LibraryError, OSError, ValueError, KeyError):
            return False
```

with:

```python
            if name == "reframe":  # every output format (Plan 5): a missing or outdated one makes it run again
                for fmt in plan.outputs():
                    gen, meta = load_reframed(self.project, n, fmt)
                    if set(meta["clips"]) != ids or not all(_nonempty(gen / m["file"]) for m in meta["clips"].values()):
                        return False
                    if (meta["width"], meta["height"]) != self.cfg.output.size(fmt):  # [output.sizes] changed
                        return False
                return self.reframes_current(n)
            if name == "colorist-look":
                if plan.look is None:
                    return False
                return _nonempty(cube_path(luts_root(self.cfg), plan.look))  # verifies the library entry too
            if name in ("compose", "qa", "checkpoint-2", "export"):
                for fmt in plan.outputs():
                    gen, report = load_draft(self.project, n, fmt)
                    if not _nonempty(gen / "draft.mp4") or report.get("plan_digest") != plan_digest(plan):
                        return False  # a format without a draft, or one made from another plan
                    if not compose_current(self.project, n, self.cfg, fmt, self.opts.captions):
                        return False  # compose would make another draft now (resized, new zones, fonts, ...)
            if name == "qa":
                return qa.qa_current(self.ctx, n, plan)  # a verdict on every current draft (Plan 5)
            if name == "export":
                return export_current(self.project, n, self.cfg, self.opts.platforms, self.opts.platform) is not None
        except (EditError, ReframeError, ComposeError, ReelError, LibraryError, OSError, ValueError, KeyError):
            return False
        return True

    def reframes_current(self, n: int) -> bool:
        """Every format's reframed clips were made from the current stitched frames, camera path, size and
        [reframe] settings (the fingerprint reframe itself would compute)."""
        plan, camera = load_reel(self.project, n)
        for inp in resolve_reel(self.project, plan, camera):
            for fmt in plan.outputs():
                _, meta = load_reframed(self.project, n, fmt)
                want = reframe_fingerprint(inp, path_for(camera.clips[inp.clip.id], fmt), self.cfg.reframe,
                                           self.cfg.output.size(fmt))
                if meta["clips"][inp.clip.id]["fingerprint"] != want:
                    return False
```

Then replace:

```python
        self.step("reframe", n, lambda: self.engines.reframe(self.project, n, self.cfg) and None)
```

with:

```python
        plan = self.plan(n)
        done = self.step("reframe", n, lambda: self.engines.reframe(self.project, n, self.cfg))
        main = done.get(plan.aspect) if isinstance(done, dict) else None
        if main and all(c.reused for c in main):  # the reel's own format is unchanged: a format was added
            return SAME_EDIT
        return None
```

Then replace:

```python
                    f"- {i.issue}" + (f" (clip {i.clip})" if i.clip else "") +
                    (f" at {i.time_s:g}s" if i.time_s is not None else "") for i in mine), "qa_issues")
```

with:

```python
                    f"- {i.issue}" + (f" (clip {i.clip})" if i.clip else "") +
                    (f" in the {i.aspect} format" if i.aspect else "") +
                    (f" at {i.time_s:g}s" if i.time_s is not None else "") for i in mine), "qa_issues")
```

Then replace:

```python
        gen, report = load_draft(self.project, n)
        grade = colorist.load_grade(self.ctx, n)
        looks = [{"name": lk.name, "reason": lk.reason,
                  "still": str(self.project.root / lk.still) if lk.still else None} for lk in grade.looks]
        qa_file = qa.qa_path(self.ctx, n)
        issues = json.loads(qa_file.read_text())["issues"] if qa_file.is_file() else []
        return draft_page(self.project.root / "review" / f"reel-{n}.html", self.project.name, n, gen / "draft.mp4",
                          report, looks, grade.chosen, issues)
```

with:

```python
        plan = self.plan(n)
        gen, report = load_draft(self.project, n, plan.aspect)
        others = [(fmt, *load_draft(self.project, n, fmt)) for fmt in plan.formats]
        grade = colorist.load_grade(self.ctx, n)
        looks = [{"name": lk.name, "reason": lk.reason,
                  "still": str(self.project.root / lk.still) if lk.still else None} for lk in grade.looks]
        qa_file = qa.qa_path(self.ctx, n)
        issues = json.loads(qa_file.read_text())["issues"] if qa_file.is_file() else []
        return draft_page(self.project.root / "review" / f"reel-{n}.html", self.project.name, n, gen / "draft.mp4",
                          report, looks, grade.chosen, issues,
                          [(fmt, fgen / "draft.mp4", frep) for fmt, fgen, frep in others])
```

Then replace:

```python
                    return jump
                continue
```

with:

```python
                    return jump
                qa.restamp(self.ctx, n, self.plan(n))  # the person chose this look: QA's verdict carries over
                continue
```

In `editz/agents/prompts/_common.md`, replace:

```markdown
You are one specialist in editz, a pipeline that turns 360° travel and action footage into short-form vertical
videos (9:16, 1080×1920) for Reels, YouTube Shorts and TikTok alike. A deterministic program runs the pipeline;
```

with:

```markdown
You are one specialist in editz, a pipeline that turns 360° travel and action footage into short-form videos
for Reels, YouTube Shorts and TikTok alike: 9:16 (1080×1920) by default, and from the same edit any other output
format the task names (16:9, 4:5, 1:1, ...). A deterministic program runs the pipeline;
```

In `editz/agents/prompts/cameraman.md`, replace:

```markdown
You frame each clip of a reel: a virtual 9:16 camera inside 360° stitched footage. You return keyframes of
yaw, pitch and horizontal field of view over the clip's source time.

Coordinates (stitched space, the only one you may use):
- yaw −180..180 degrees (+ turns right), pitch −90..90 (+ looks up), `fov` 20..120 degrees (horizontal, of the
  9:16 frame; 60–80 for most shots, wider for scale, narrower for detail), optional `roll` −45..45.
```

with:

```markdown
You frame each clip of a reel: a virtual camera inside 360° stitched footage, for the reel's own output format
(9:16 unless the task says otherwise). You return keyframes of yaw, pitch and field of view over the clip's
source time.

Coordinates (stitched space, the only one you may use):
- yaw −180..180 degrees (+ turns right), pitch −90..90 (+ looks up), `fov` 20..120 degrees (always the
  horizontal field of a 9:16 frame; 60–80 for most shots, wider for scale, narrower for detail), optional
  `roll` −45..45. Every other format keeps that frame's vertical field of view and is wider or narrower
  (16:9 is capped at 120 degrees wide, so it shows a little less height).
```

Then replace:

```markdown
- `subjects`: the track ids that captions must keep clear of (leave unset to keep clear of every track).
Return one entry per clip id, each with a one-line reason.
```

with:

```markdown
- `subjects`: the track ids that captions must keep clear of (leave unset to keep clear of every track).
- Other formats: editz adapts your path to each of them. Check a format with `stitched_view` (its `aspect`).
  Only when a format loses the subject (e.g. two riders side by side in 16:9), give that clip `overrides`:
  {"16:9": [keyframes]}, same rules as `keyframes`. submit_result rejects a path that loses a tracked subject
  in another format.
Return one entry per clip id, each with a one-line reason.
```

In `editz/agents/prompts/director.md`, replace:

```markdown
You plan short vertical videos (reels) from scored candidate moments, a music library and a font library.
```

with:

```markdown
You plan short videos (reels) from scored candidate moments, a music library and a font library.
```

Then replace:

```markdown
- Leave `look`, `platforms`, `platform` and `placement` unset; editz fills them from the run options. Leave each
  clip's `stitched` unset.
```

with:

```markdown
- Leave `look`, `platforms`, `platform`, `placement`, `aspect` and `formats` unset; editz fills them from the run
  options. Leave each clip's `stitched` unset.
- The task names the output formats. Compose for the first; the same cues and clips are also made in the others
  (each gets its own text layout), so keep text short enough for the narrowest one.
```

In `editz/agents/prompts/qa.md`, replace:

```markdown
You check a draft of a short vertical video against its plan before it is exported. You see frames sampled
from the draft (labelled with their reel time) and the plan and render reports.
```

with:

```markdown
You check a draft of a short video against its plan before it is exported. You see frames sampled from the
draft (labelled with their reel time, and with the output format when there are several) and the plan and
render reports. Each format is its own video: judge each one's framing and text.
```

Then replace:

```markdown
Each issue names the stage that should fix it, the clip id and reel time when you can tell, and a concrete
description of the problem. Mark cosmetic issues `minor`; anything that should block export is `major`.
```

with:

```markdown
Each issue names the stage that should fix it, the clip id and reel time when you can tell, the `aspect` when the
problem is in one format only, and a concrete description of the problem. Mark cosmetic issues `minor`; anything that should block export is `major`.
```

In `editz/agents/qa.py`, replace:

```python
overlap and contrast; those become automatic issues, so QA can't pass a draft that fails them."""
from pathlib import Path

from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.schemas import QAIssue, QAOutput
from editz.agents.stills import sample_video
from editz.compose import load_draft
from editz.edit import ReelPlan
from editz.fsutil import write_json
```

with:

```python
overlap and contrast; those become automatic issues, so QA can't pass a draft that fails them.

Output formats (Plan 5): QA sees every format's draft (the image budget split between them, frames labelled
with the format) and every format's automatic checks; a format's caption and framing problems name it
(QAIssue.aspect), and a subject a format loses (compose.json `framing`) goes back to the Cameraman."""
import json
from pathlib import Path

from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.runner import AgentFailed
from editz.agents.schemas import QAIssue, QAOutput
from editz.agents.stills import sample_video
from editz.aspects import slug
from editz.compose import load_draft
from editz.edit import ReelPlan
from editz.fsutil import read_json, write_json
```

Then replace:

```python
def static_issues(report: dict) -> list[QAIssue]:
    out = []
    if not report["beats"]["ok"]:
        off = [c for c in report["beats"]["cuts"] if c.get("off_frames") is None or abs(c["off_frames"]) > 1]
        out.append(QAIssue(stage="director", issue=f"cuts off the beat grid: {off}"))
    for name, fits in report.get("fits", {}).items():
        if not fits:
            out.append(QAIssue(stage="director", issue=f"{report['duration_s']}s is over the {name} duration cap"))
    if report["music"].get("short_by_s", 0) > 0:
        out.append(QAIssue(stage="director", issue=f"the track runs out {report['music']['short_by_s']}s early"))
```

with:

```python
def static_issues(report: dict, aspect: str | None = None) -> list[QAIssue]:
    """Issues compose already measured. `aspect`: another format's draft (its captions and framing only: the cuts
    and music are the same in every format)."""
    if aspect is not None:  # each format's own platforms have their own duration caps (feed: 140 s)
        out = [i.model_copy(update={"aspect": aspect}) for i in _cap_issues(report) + _caption_issues(report)]
        for lost in report.get("framing", []):
            out.append(QAIssue(stage="cameraman", clip=lost["clip"], aspect=aspect,
                               severity="major" if lost["major"] else "minor",
                               issue=f"subject #{lost['track']} ({lost['label']}) leaves the {aspect} frame in "
                                     f"{lost['frames']} of {lost['shown']} frames from {lost['first_t']}s (source); "
                                     f"give the clip overrides[\"{aspect}\"] keyframes"))
        return out
    out = []
    if not report["beats"]["ok"]:
        off = [c for c in report["beats"]["cuts"] if c.get("off_frames") is None or abs(c["off_frames"]) > 1]
        out.append(QAIssue(stage="director", issue=f"cuts off the beat grid: {off}"))
    out += _cap_issues(report)
    if report["music"].get("short_by_s", 0) > 0:
        out.append(QAIssue(stage="director", issue=f"the track runs out {report['music']['short_by_s']}s early"))
    return out + _caption_issues(report)


def _cap_issues(report: dict) -> list[QAIssue]:
    return [QAIssue(stage="director", issue=f"{report['duration_s']}s is over the {name} duration cap")
            for name, fits in report.get("fits", {}).items() if not fits]


def _caption_issues(report: dict) -> list[QAIssue]:
    out = []
```

Then replace:

```python
def qa_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "qa.json"


def run_qa(ctx: RunContext, reel: int, plan: ReelPlan) -> QAOutput:
    gen, report = load_draft(ctx.project, reel)
    a = ctx.agent("qa")
    frames = sample_video(gen / "draft.mp4", report["duration_s"], ctx.cfg.agents.qa_fps, ctx.cfg.agents.qa_width,
                          a.max_images, reel_dir(ctx.project, reel) / "qa" / "frames")
    auto_all = static_issues(report)
    auto = sorted(auto_all, key=lambda i: i.severity != "major")[:MAX_ISSUES - AGENT_SLOTS]
    content = [task(f"Check the draft of reel {reel} ({report['duration_s']}s). Frames are labelled with their "
                    "reel time."),
               untrusted("plan", {"clips": report["clips"], "cues": [c.model_dump(mode="json", exclude={"placed"})
                                                                      for c in plan.cues],
                                  "look": plan.look, "music": plan.music.model_dump(mode="json")}),
               untrusted("automatic_checks", {"issues": [i.model_dump(mode="json") for i in auto],
                                              "more_issues_not_shown": len(auto_all) - len(auto),
                                              "captions": [{k: v for k, v in c.items() if k in (
                                                  "role", "text", "start_s", "end_s", "x", "y", "size",
                                                  "inside_safe_zone", "subject_overlap", "contrast_ok")}
                                                  for c in report.get("captions", [])]})]
    content += [image(p, f"t={t:.2f}s") for t, p in frames]
```

with:

```python
class QABudget(AgentFailed):
    """The image budget can't show QA every format: fail before the call (never a text-only pass)."""


def frame_quotas(formats: list[str], main: str, max_images: int, minimum: int) -> dict[str, int]:
    """Images per format: an equal share, the remainder to the reel's own format; never under `minimum`."""
    share, extra = divmod(max_images, len(formats))
    if share < minimum:
        raise QABudget(f"QA needs at least {minimum} frames per format: {minimum * len(formats)} images for "
                       f"{len(formats)} formats ({', '.join(formats)}), but [agents.qa] max_images is {max_images}; "
                       "raise it or use fewer --aspects")
    return {f: share + (extra if f == main else 0) for f in formats}


def qa_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "qa.json"


def qa_current(ctx: RunContext, reel: int, plan: ReelPlan) -> bool:
    """qa.json is a valid verdict on EVERY current draft: a new format or a changed draft means QA again."""
    data = read_json(qa_path(ctx, reel))
    drafts = data.pop("drafts", None)
    QAOutput.model_validate_json(json.dumps(data))
    want = {fmt: load_draft(ctx.project, reel, fmt)[1]["fingerprint"] for fmt in plan.outputs()}
    return drafts == want


def qa_width(width: int, size: tuple[int, int]) -> int:
    """[agents] qa_width is the short side of a sampled frame: the frame's width for that short side."""
    w, h = size
    return max(2, round(width * w / min(w, h) / 2) * 2)


def restamp(ctx: RunContext, reel: int, plan: ReelPlan) -> None:
    """A look picked at checkpoint 2 re-composes the drafts; the person approved that change, so QA's verdict is
    kept and re-tied to the new drafts (Plan 3's rule: a look change re-runs compose only). Any other change to
    a draft still means QA again."""
    path = qa_path(ctx, reel)
    if path.is_file():
        data = read_json(path)
        data["drafts"] = {fmt: load_draft(ctx.project, reel, fmt)[1]["fingerprint"] for fmt in plan.outputs()}
        write_json(path, data)


def run_qa(ctx: RunContext, reel: int, plan: ReelPlan) -> QAOutput:
    formats = plan.outputs()
    drafts = {fmt: load_draft(ctx.project, reel, fmt) for fmt in formats}
    gen, report = drafts[plan.aspect]
    a = ctx.agent("qa")
    many = len(formats) > 1
    minimum = ctx.cfg.agents.qa_min_frames_per_format
    quotas = frame_quotas(formats, plan.aspect, a.max_images, minimum)
    frames = []
    for fmt, (fgen, frep) in drafts.items():
        folder = "frames" if fmt == plan.aspect else f"frames-{slug(fmt)}"
        width = qa_width(ctx.cfg.agents.qa_width, tuple(frep.get("size") or ctx.cfg.output.size(fmt)))
        # at least the minimum even when qa_fps is low (sample_video caps the rate at quota / duration), but never
        # faster than the draft itself (that would only repeat frames)
        fps = min(max(ctx.cfg.agents.qa_fps, (minimum + 0.5) / max(frep["duration_s"], 1e-3)),
                  float(frep.get("fps") or 240))
        got = sample_video(fgen / "draft.mp4", frep["duration_s"], fps, width, quotas[fmt],
                           reel_dir(ctx.project, reel) / "qa" / folder)
        if len(got) < minimum:  # what was actually decoded, not the allocation: never judge on fewer frames
            raise QABudget(f"only {len(got)} frame(s) could be sampled from the {fmt} draft ({frep['duration_s']}s); "
                           f"QA needs at least {minimum} per format ([agents] qa_min_frames_per_format)")
        frames += [(fmt, t, p) for t, p in got]
    auto_all = static_issues(report) + [i for fmt, (_, frep) in drafts.items() if fmt != plan.aspect
                                        for i in static_issues(frep, fmt)]
    auto = sorted(auto_all, key=lambda i: i.severity != "major")[:MAX_ISSUES - AGENT_SLOTS]
    which = f" in {len(formats)} formats ({', '.join(formats)}; frames are labelled with the format too)" if many \
        else ""
    content = [task(f"Check the draft of reel {reel} ({report['duration_s']}s){which}. Frames are labelled with "
                    "their reel time."),
               untrusted("plan", {"clips": report["clips"], "cues": [c.model_dump(mode="json", exclude={
                   "placed", "placements"}) for c in plan.cues], "look": plan.look,
                   "music": plan.music.model_dump(mode="json")}),
               untrusted("automatic_checks", {"issues": [i.model_dump(mode="json", exclude_none=True) for i in auto],
                                              "more_issues_not_shown": len(auto_all) - len(auto),
                                              "captions": [{**({"aspect": fmt} if many else {}),
                                                            **{k: v for k, v in c.items() if k in (
                                                                "role", "text", "start_s", "end_s", "x", "y", "size",
                                                                "inside_safe_zone", "subject_overlap", "contrast_ok")}}
                                                           for fmt, (_, frep) in drafts.items()
                                                           for c in frep.get("captions", [])]})]
    content += [image(p, f"[{fmt}] t={t:.2f}s" if many else f"t={t:.2f}s") for fmt, t, p in frames]
```

Then replace:

```python
    write_json(qa_path(ctx, reel), merged.model_dump(mode="json"))
```

with:

```python
    write_json(qa_path(ctx, reel), {**merged.model_dump(mode="json"),
                                    "drafts": {fmt: frep.get("fingerprint") for fmt, (_, frep) in drafts.items()}})
```

In `editz/agents/review.py`, replace:

```python
def draft_page(path: Path, project: str, reel: int, draft: Path, report: dict, looks: list[dict],
               chosen: str | None, issues: list[dict]) -> Path:
    look_html = "".join(
        f"<figure>{img(path, Path(lk['still']) if lk.get('still') else None, lk['name'])}<figcaption>{k}. "
        f"<b>{esc(lk['name'])}</b>{' (chosen)' if lk['name'] == chosen else ''} — {esc(lk.get('reason'))}"
        "</figcaption></figure>" for k, lk in enumerate(looks, 1))
    rows = "".join(f"<tr><td>{esc(i['stage'])}</td><td>{esc(i.get('severity'))}</td><td>{esc(i.get('clip'))}</td>"
                   f"<td>{esc(i.get('time_s'))}</td><td>{esc(i['issue'])}</td></tr>" for i in issues)
    beats = report.get("beats", {})
    fits = ", ".join(f"{esc(k)} {'ok' if v else 'TOO LONG'}" for k, v in report.get("fits", {}).items())
    body = (f"<h1>{esc(project)} reel {reel}: checkpoint 2 — the draft</h1>"
            f"<video controls width='360' src='{rel(path, draft)}'></video>"
            f"<p>{report.get('duration_s')}s, cuts on beats: "
            f"<span class='{'ok' if beats.get('ok') else 'bad'}'>{'yes' if beats.get('ok') else 'no'}</span>, "
            f"loudness {esc(report.get('music', {}).get('draft_lufs'))} LUFS, platforms: {fits}</p>"
            f"<h2>Looks</h2><div class='looks'>{look_html or '<p class=muted>none</p>'}</div>"
            f"<h2>Open QA issues</h2>"
            + (f"<table><tr><th>stage</th><th>severity</th><th>clip</th><th>reel s</th><th>issue</th></tr>{rows}</table>"
```

with:

```python
def _formats(path: Path, others: list[tuple[str, Path, dict]]) -> str:
    """The reel's other output formats (Plan 5): each draft with its own platforms and framing notes."""
    if not others:
        return ""
    parts = []
    for fmt, draft, report in others:
        fits = ", ".join(f"{esc(k)} {'ok' if v else 'TOO LONG'}" for k, v in report.get("fits", {}).items())
        lost = "".join(f"<li class='bad'>clip {esc(x['clip'])}: subject #{esc(x['track'])} ({esc(x['label'])}) out of "
                       f"frame in {esc(x['frames'])} of {esc(x['shown'])} frames</li>" for x in report.get("framing", []))
        parts.append(f"<figure><figcaption><b>{esc(fmt)}</b> — platforms: {fits}</figcaption>"
                     f"<video controls width='360' src='{rel(path, draft)}'></video>"
                     + (f"<ul>{lost}</ul>" if lost else "") + "</figure>")
    return "<h2>Other formats</h2>" + "".join(parts)


def draft_page(path: Path, project: str, reel: int, draft: Path, report: dict, looks: list[dict],
               chosen: str | None, issues: list[dict], others: list[tuple[str, Path, dict]] = ()) -> Path:
    look_html = "".join(
        f"<figure>{img(path, Path(lk['still']) if lk.get('still') else None, lk['name'])}<figcaption>{k}. "
        f"<b>{esc(lk['name'])}</b>{' (chosen)' if lk['name'] == chosen else ''} — {esc(lk.get('reason'))}"
        "</figcaption></figure>" for k, lk in enumerate(looks, 1))
    rows = "".join(f"<tr><td>{esc(i['stage'])}</td><td>{esc(i.get('severity'))}</td><td>{esc(i.get('clip'))}</td>"
                   f"<td>{esc(i.get('aspect') or '')}</td><td>{esc(i.get('time_s'))}</td><td>{esc(i['issue'])}</td></tr>"
                   for i in issues)
    beats = report.get("beats", {})
    fits = ", ".join(f"{esc(k)} {'ok' if v else 'TOO LONG'}" for k, v in report.get("fits", {}).items())
    fmt = esc(report.get("aspect", "9:16"))
    body = (f"<h1>{esc(project)} reel {reel}: checkpoint 2 — the draft</h1><p><b>{fmt}</b></p>"
            f"<video controls width='360' src='{rel(path, draft)}'></video>"
            f"<p>{report.get('duration_s')}s, cuts on beats: "
            f"<span class='{'ok' if beats.get('ok') else 'bad'}'>{'yes' if beats.get('ok') else 'no'}</span>, "
            f"loudness {esc(report.get('music', {}).get('draft_lufs'))} LUFS, platforms: {fits}</p>"
            + _formats(path, list(others)) +
            f"<h2>Looks</h2><div class='looks'>{look_html or '<p class=muted>none</p>'}</div>"
            f"<h2>Open QA issues</h2>"
            + (f"<table><tr><th>stage</th><th>severity</th><th>clip</th><th>format</th><th>reel s</th><th>issue</th></tr>"
               f"{rows}</table>"
```

In `editz/agents/schemas.py`, replace:

```python
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from editz.edit import ClipId, Keyframe, LookName, ReelPlan
from editz.looks import Look
```

with:

```python
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from editz.aspects import Aspect
from editz.edit import ClipId, Keyframe, LookName, ReelPlan
from editz.looks import Look
```

Then replace:

```python
    subjects: list[int] | None = None  # track ids captions must keep clear of (default: all)
    reason: Reason = ""
```

with:

```python
    subjects: list[int] | None = None  # track ids captions must keep clear of (default: all)
    # other keyframes for one of the reel's other output formats (Plan 5): only when the shared path can't frame it
    overrides: Annotated[dict[Aspect, Annotated[list[Keyframe], Field(min_length=1, max_length=64)]],
                         Field(max_length=6)] = {}
    reason: Reason = ""
```

Then replace:

```python
    clip: ClipId | None = None
    time_s: Annotated[float, Field(ge=0)] | None = None  # reel seconds
```

with:

```python
    clip: ClipId | None = None
    aspect: Aspect | None = None  # the output format the issue is in (None: every format / the reel's own)
    time_s: Annotated[float, Field(ge=0)] | None = None  # reel seconds
```

In `editz/agents/tools.py`, replace:

```python
from editz.beats import BeatsError, beats_for
```

with:

```python
from editz.aspects import DEFAULT_ASPECT, Aspect, fit_long
from editz.beats import BeatsError, beats_for
from editz.camera import lens
```

Then replace:

```python
    platforms: list[str] = field(default_factory=list)
```

with:

```python
    platforms: list[str] = field(default_factory=list)  # the platforms of `aspect`
    aspect: str = DEFAULT_ASPECT  # the reel's own output format (Plan 5)
```

Then replace:

```python
        zone = safe_zone_for(ctx.cfg, ctx.platforms)
        out = ctx.out("text")
        taken = False
        try:
            if not ctx.budget.take():
                report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                      size=(540, 960), render=False)
                return ToolResult(json.dumps({"note": "image budget used up: layout only", "items": report["items"]}))
            taken = True
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=(540, 960))
        except TextError as e:  # no libass: layout and contrast only
            if taken:  # refund only an image that was actually taken
                ctx.budget.left += 1
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=(540, 960), render=False)
```

with:

```python
        zone = safe_zone_for(ctx.cfg, ctx.platforms, ctx.aspect)
        size = fit_long(ctx.cfg.output.size(ctx.aspect), 960)  # 540x960 for 9:16
        out = ctx.out("text")
        taken = False
        try:
            if not ctx.budget.take():
                report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                      size=size, render=False, aspect=ctx.aspect)
                return ToolResult(json.dumps({"note": "image budget used up: layout only", "items": report["items"]}))
            taken = True
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=size, aspect=ctx.aspect)
        except TextError as e:  # no libass: layout and contrast only
            if taken:  # refund only an image that was actually taken
                ctx.budget.left += 1
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=size, render=False, aspect=ctx.aspect)
```

Then replace:

```python
    yaw: Annotated[float, Field(ge=-180, le=180)]
    pitch: Annotated[float, Field(ge=-90, le=90)]
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0


def stitched_view_tool(ctx: ToolContext, clips: dict[str, StitchedClip]) -> ToolSpec:
    def run(a: ViewArgs) -> ToolResult:
        clip = _lookup(clips, a.clip, "clip")
        if not ctx.budget.take():
            return _no_budget()
        out = ctx.out(f"view-{a.clip}")
        stitched_view(ctx.project, clip, a.t, a.yaw, a.pitch, a.fov, out)
        t = clip.frame_at(a.t) / clip.fps
        return _image(ctx, out, f"clip {a.clip} at {t:.2f}s yaw {a.yaw:g} pitch {a.pitch:g} fov {a.fov:g}",
                      {"t_used": round(t, 3)})

    return _tool("stitched_view", "Render the 9:16 view a keyframe would show: clip id, source time t, yaw, pitch "
                 "and horizontal fov (stitched space).", ViewArgs, run, ctx)


class TrackArgs(BaseModel):
```

with:

```python
    yaw: Annotated[float, Field(ge=-180, le=180)]
    pitch: Annotated[float, Field(ge=-90, le=90)]
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0
    aspect: Aspect | None = None  # an output format of the reel (default: its own)


def stitched_view_tool(ctx: ToolContext, clips: dict[str, StitchedClip], formats: list[str] | None = None) -> ToolSpec:
    formats = formats or [ctx.aspect]

    def run(a: ViewArgs) -> ToolResult:
        clip = _lookup(clips, a.clip, "clip")
        fmt = a.aspect or ctx.aspect
        if fmt not in formats:
            raise ValueError(f"aspect {fmt} is not a format of this reel ({', '.join(formats)})")
        if not ctx.budget.take():
            return _no_budget()
        size = fit_long(ctx.cfg.output.size(fmt), 480)  # 270x480 for 9:16
        out = ctx.out(f"view-{a.clip}")
        stitched_view(ctx.project, clip, a.t, a.yaw, a.pitch, lens(a.fov, *size).h_fov, out, size=size)
        t = clip.frame_at(a.t) / clip.fps
        return _image(ctx, out, f"clip {a.clip} at {t:.2f}s yaw {a.yaw:g} pitch {a.pitch:g} fov {a.fov:g} in {fmt}",
                      {"t_used": round(t, 3)})

    return _tool("stitched_view", "Render the view a keyframe would show: clip id, source time t, yaw, pitch and fov "
                 "(the horizontal fov of a 9:16 frame, stitched space), in one of the reel's output formats "
                 "(aspect, default: the reel's own).", ViewArgs, run, ctx)


class TrackArgs(BaseModel):
```

In `editz/aspects.py`, replace:

```python
Size = Annotated[tuple[int, int], BeforeValidator(_parse_size), AfterValidator(_check_size)]


def check_size_matches(aspect: str, size: tuple[int, int]) -> None:
    w, h = size
    if abs((w / h) / ratio(aspect) - 1) > SIZE_TOLERANCE:
```

with:

```python
Size = Annotated[tuple[int, int], BeforeValidator(_parse_size), AfterValidator(_check_size)]


def fit_long(size: tuple[int, int], long: int) -> tuple[int, int]:
    """Scale a frame size so its long side is `long` (even sides): preview and agent-view sizes."""
    w, h = size
    k = long / max(w, h)
    return max(2, round(w * k / 2) * 2), max(2, round(h * k / 2) * 2)


def check_size_matches(aspect: str, size: tuple[int, int]) -> None:
    w, h = size
    if abs((w / h) / ratio(aspect) - 1) > SIZE_TOLERANCE:
```

In `editz/cli_agents.py`, replace:

```python
from editz.cli_reel import parse_captions
```

with:

```python
from editz.cli_reel import parse_captions, parse_formats
```

Then replace:

```python
    budget_usd: Annotated[float | None, typer.Option("--budget-usd", min=0.01, help="Agent spend cap.")] = None,
) -> None:
```

with:

```python
    budget_usd: Annotated[float | None, typer.Option("--budget-usd", min=0.01, help="Agent spend cap.")] = None,
    aspects: Annotated[str | None, typer.Option("--aspects", help="Output formats, e.g. 9:16,16:9,4:5; the first is "
                                                "the one composed for (default: [output] default_aspect).")] = None,
) -> None:
```

Then replace:

```python
                    platforms, platform)
    try:
```

with:

```python
                    platforms, platform)
    opts.aspects = parse_formats(aspects, None) or []  # Plan 5
    try:
```

In `editz/config.py`, replace:

```python
    qa_width: int = Field(360, ge=90, le=1080, multiple_of=2)
    max_overlap: float = Field(0.25, ge=0, le=1)  # share of a reel's source time another reel may reuse
```

with:

```python
    qa_width: int = Field(360, ge=90, le=1080, multiple_of=2)
    qa_min_frames_per_format: int = Field(3, ge=1, le=20)  # QA fails before the call if qa.max_images can't cover it
    max_overlap: float = Field(0.25, ge=0, le=1)  # share of a reel's source time another reel may reuse
```

Then regenerate the prompt snapshots (the prompt texts changed on purpose; review the diff):

Run: `EDITZ_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_agents_prompting.py -q`

Expected: PASS (`9 passed`)

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_agents_formats.py tests/test_agents_formats_resume.py tests/test_agents_qa.py tests/test_agents_prompting.py -q`

Expected: PASS (`33 passed`)

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q`

Expected: PASS (`995 passed, 18 skipped`)

- [ ] **Step 7: Commit**

```bash
git add editz/agents/cameraman.py editz/agents/context.py editz/agents/director.py editz/agents/orchestrator.py editz/agents/prompts/_common.md editz/agents/prompts/cameraman.md editz/agents/prompts/director.md editz/agents/prompts/qa.md editz/agents/qa.py editz/agents/review.py editz/agents/schemas.py editz/agents/tools.py editz/aspects.py editz/cli_agents.py editz/config.py tests/test_agents_formats.py tests/test_agents_formats_resume.py tests/test_agents_qa.py tests/snapshots/agents
git commit -m "feat: agents plan, frame, check and approve every output format; editz run --aspects"
```

---

### Task 12: Docs and the real-sample run in three formats

**Files:**
- Modify: `README.md`
- Modify: `config.toml`
- Modify: `docs/superpowers/specs/2026-10-18-editz-design.md`
- Modify: `tests/test_reel_sample.py` (test)

- [ ] **Step 1: Decisions**

- README: the formats table, `--aspects`, the FOV rule in one paragraph, the roadmap row. The spec: goal wording,
  an "Output formats" bullet under Target platforms, the CLI table. `config.toml`: `[output]` (commented), the new
  platforms, `qa_min_frames_per_format`. Wording stays platform-neutral.
- `test_reel_sample.py` gains `test_real_reel_in_three_formats` (opt-in, needs the sample).

- [ ] **Step 2: Extend the opt-in real-sample test**

In `tests/test_reel_sample.py`, replace:

```python
  projection), written as a Plan 2a frames entry with three ranges, then reframe -> compose -> export x3.
- test_real_reel_from_mediasdk_frames: the real path, Plan 2a's stitch-frames in the container (also needs
```

with:

```python
  projection), written as a Plan 2a frames entry with three ranges, then reframe -> compose -> export x3.
- test_real_reel_in_three_formats (Plan 5): the same ffmpeg-stitched frames, one edit -> 9:16 + 16:9 + 4:5
  reframed, composed (with captions when libass is there) and exported for every platform of each format.
- test_real_reel_from_mediasdk_frames: the real path, Plan 2a's stitch-frames in the container (also needs
```

Then replace:

```python
from editz.compose import run_compose
from editz.config import Config, PathsConfig
from editz.export import run_export
from editz.fonts import add_font
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe, run_probe
from editz.project import create_project
from editz.reframe import run_reframe
```

with:

```python
from editz.compose import run_compose_all
from editz.config import Config, PathsConfig
from editz.export import run_export
from editz.fonts import add_font
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe, run_probe
from editz.project import create_project
from editz.reframe import run_reframe, run_reframe_all
```

Then replace:

```python
def _reel(tmp_path: Path, project, sid: str, key: str, fps: int | str = "source") -> dict:
    """Plan three clips on the beat, pan the camera, reframe, compose and export for all three platforms."""
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", seconds=16)
    clips = [{"id": f"c{i}", "source": sid, "stitched": key, "frames": list(r)} for i, r in enumerate(RANGES)]
    plan = {"version": 1, "reel": 1, "fps": fps, "clips": clips, "music": {"track": "click.mp3",
                                                "fade_out_s": 0.5}}
```

with:

```python
def _reel(tmp_path: Path, project, sid: str, key: str, fps: int | str = "source", formats: list[str] | None = None) -> dict:
    """Plan three clips on the beat, pan the camera, reframe, compose and export for all three platforms."""
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", seconds=16)
    clips = [{"id": f"c{i}", "source": sid, "stitched": key, "frames": list(r)} for i, r in enumerate(RANGES)]
    plan = {"version": 1, "reel": 1, "fps": fps, "clips": clips, "music": {"track": "click.mp3",
                                                "fade_out_s": 0.5}, "formats": formats or []}
```

Then replace:

```python
    clips_out = run_reframe(project, 1, cfg)
    assert [c.frames for c in clips_out] == [50, 50, 50]
    report = run_compose(project, 1, cfg, no_text=not has_text)
    rate = 25 if fps == "source" else fps  # the X5 records 25 fps; "source" keeps it, an integer converts
    assert (report["fps"], report["frames"], report["duration_s"], report["beats"]["ok"]) == (rate, 6 * rate, 6.0, True)
    assert all(c["inside_safe_zone"] for c in report["captions"])
```

with:

```python
    for clips_out in run_reframe_all(project, 1, cfg).values():
        assert [c.frames for c in clips_out] == [50, 50, 50]
    rate = 25 if fps == "source" else fps  # the X5 records 25 fps; "source" keeps it, an integer converts
    for report in run_compose_all(project, 1, cfg, no_text=not has_text).values():
        assert (report["fps"], report["frames"], report["duration_s"], report["beats"]["ok"]) == (
            rate, 6 * rate, 6.0, True)
        assert all(c["inside_safe_zone"] for c in report["captions"])
```

Then replace:

```python
@pytest.mark.parametrize("fps", ["source", 30])
def test_real_reel_from_ffmpeg_frames(tmp_path: Path, fps):
```

with:

```python
def _ffmpeg_frames(tmp_path: Path):
```

Then replace:

```python
    _reel(tmp_path, project, sid, KEY_A, fps)
```

with:

```python
    return project, sid


@pytest.mark.parametrize("fps", ["source", 30])
def test_real_reel_from_ffmpeg_frames(tmp_path: Path, fps):
    project, sid = _ffmpeg_frames(tmp_path)
    _reel(tmp_path, project, sid, KEY_A, fps)


def test_real_reel_in_three_formats(tmp_path: Path):
    """One edit of the real clip -> 9:16 + 16:9 + 4:5 at full size, every platform of each format.
    EDITZ_SAMPLE_OUT=<folder> keeps the exports there to look at (never inside the repo)."""
    import shutil
    project, sid = _ffmpeg_frames(tmp_path)
    result = _reel(tmp_path, project, sid, KEY_A, formats=["16:9", "4:5"])
    assert result["outputs"] == {"9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"]}
    sizes = {k: e["checks"]["file"]["size"]["got"] for k, e in result["platforms"].items()}
    assert sizes == {"reels": "1080x1920", "shorts": "1080x1920", "tiktok": "1080x1920", "youtube": "1920x1080",
                     "feed": "1080x1350"}
    keep = os.environ.get("EDITZ_SAMPLE_OUT")
    if keep:
        out = Path(keep).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        for k, e in result["platforms"].items():
            shutil.copy(Path(result["dir"]) / e["file"], out / e["file"])
```

- [ ] **Step 3: Update the docs and config.toml**

In `README.md`, replace:

```markdown
Turn Insta360 X5 360° footage into ready-to-post short-form vertical video: Instagram Reels, YouTube Shorts and TikTok from one edit.

A team of Claude subagents works over a deterministic media CLI:

- **Scout** finds the interesting moments.
- **Director** plans a beat-synced 30 s edit with hook text and captions.
- **Colorist** grades the clips and saves each look as a reusable `.cube` LUT.
- **Cameraman** frames the 9:16 shot inside the 360° sphere.
```

with:

```markdown
Turn Insta360 X5 360° footage into ready-to-post short-form video: Instagram Reels, YouTube Shorts and TikTok from one edit, in 9:16 by default and in 16:9, 4:5, 1:1, 4:3 or any W:H from the same edit.

A team of Claude subagents works over a deterministic media CLI:

- **Scout** finds the interesting moments.
- **Director** plans a beat-synced 30 s edit with hook text and captions.
- **Colorist** grades the clips and saves each look as a reusable `.cube` LUT.
- **Cameraman** frames the shot inside the 360° sphere (9:16 by default; every other format follows the same path).
```

Then replace:

````markdown
uv run editz reframe trip --reel 1                  # stitched frames + camera.json → 9:16 clips
uv run editz compose trip --reel 1                  # speed ramps, look, captions (libass), music → draft.mp4
uv run editz export trip --reel 1 --platforms reels,shorts,tiktok
```
````

with:

````markdown
uv run editz reframe trip --reel 1                  # stitched frames + camera.json → clips in each format
uv run editz compose trip --reel 1                  # speed ramps, look, captions (libass), music → draft.mp4
uv run editz export trip --reel 1 --platforms reels,shorts,tiktok
uv run editz export trip --reel 1 --aspects 16:9    # just one of the plan's formats (plan.json "formats")
```

Output formats: 9:16 (1080×1920) is the default. A plan can add others (`"formats": ["16:9", "4:5"]`, or
`editz run --aspects 9:16,16:9,4:5`); each is reframed, captioned and exported on its own, from the same edit:

| Format | Size | Exported for (default) |
| --- | --- | --- |
| 9:16 | 1080×1920 | `reels`, `shorts`, `tiktok` |
| 16:9 | 1920×1080 | `youtube` (`youtube.mp4`) |
| 4:5, 1:1 | 1080×1350, 1080×1080 | `feed` (`feed.mp4`, `feed-1x1.mp4`) |
| 4:3, any W:H | 1440×1080, short side 1080 | `master` (`master-4x3.mp4`) |

Sizes live in `[output.sizes]`; each platform lists the formats it takes and a safe zone per format. A camera
keyframe's `fov` is the horizontal field of a 9:16 frame: other formats keep its vertical field (16:9 is capped
at 120° wide), and `camera.json` may give a format its own keyframes (`overrides`).
````

Then replace:

```markdown
uv run editz run trip --auto --reels 3 --length 25 --platforms reels,shorts --budget-usd 8
uv run editz run trip --from cameraman  # redo from a stage (finished stages are skipped otherwise)
```

with:

```markdown
uv run editz run trip --auto --reels 3 --length 25 --platforms reels,shorts --budget-usd 8
uv run editz run trip --aspects 9:16,16:9,4:5      # one edit, three formats (add one later the same way)
uv run editz run trip --from cameraman  # redo from a stage (finished stages are skipped otherwise)
```

Then replace:

```markdown
| 3 | Agent orchestrator, five subagents, checkpoints, `--reels` / `--auto` | ✅ done (scripted agents end to end; live run opt-in) |

## Notes

- The Insta360 SDK binaries and headers are proprietary and are **not** in this repo. `scripts/vendor-sdks.sh` extracts them locally from your own SDK download.
- Platforms: one 9:16 master keeps text inside every selected platform's safe zone, and `export` writes one file per platform from presets in `config.toml`.
- Music: editz cuts to whatever is in `music/`. Each export also comes as a silent version plus an audio cue, so you can attach a trending sound inside the app.
```

with:

```markdown
| 3 | Agent orchestrator, five subagents, checkpoints, `--reels` / `--auto` | ✅ done (scripted agents end to end; live run opt-in) |
| 5 | Output formats: 9:16 default, 16:9, 4:5, 1:1, 4:3, custom W:H from one edit | ✅ done (9:16 + 16:9 + 4:5 from one real X5 edit) |

## Notes

- The Insta360 SDK binaries and headers are proprietary and are **not** in this repo. `scripts/vendor-sdks.sh` extracts them locally from your own SDK download.
- Platforms: each output format keeps its text inside every selected platform's safe zone for that format, and `export` writes one file per (platform, format) from presets in `config.toml`.
- Music: editz cuts to whatever is in `music/`. Each export also comes as a silent version plus an audio cue, so you can attach a trending sound inside the app.
```

In `config.toml`, replace:

```toml
# Safe zones: margins (fractions of the 1080x1920 frame) covered by each app's UI. Text stays inside the
# intersection of the selected platforms (default all three: top 0.14, bottom 0.22, left 0.06, right 0.15).
```

with:

```toml
# Safe zones: margins (fractions of the frame) covered by each app's UI, per output format. Text stays inside the
# intersection of the selected platforms (9:16 default, all three: top 0.14, bottom 0.22, left 0.06, right 0.15).
# Plan 5 platforms: youtube (16:9), feed (4:5, and 1:1 in safe_zones."1:1"), master (any format), e.g.
# [platforms.feed.safe_zones."1:1"]
# top = 0.05
```

Then replace:

```toml
[reframe]
# width = 1080
# height = 1920
```

with:

```toml
[output]
# default_aspect = "9:16"    # the format `editz run` plans for without --aspects (a plan.json says its own)
# short_side = 1080          # formats without a sizes entry (e.g. 21:9 -> 2520x1080)
# [output.sizes]             # one size per format (even sides; [reframe] width/height moved here)
# "9:16" = "1080x1920"
# "16:9" = "1920x1080"
# "4:5" = "1080x1350"
# "1:1" = "1080x1080"
# "4:3" = "1440x1080"

[reframe]
```

Then replace:

```toml
# qa_fps = 2.0               # draft frames per second QA sees (lowered to fit [agents.qa] max_images)
# length_tolerance_s = 5.0   # the Director's reels must be --length +- this
```

with:

```toml
# qa_fps = 2.0               # draft frames per second QA sees (lowered to fit [agents.qa] max_images)
# qa_min_frames_per_format = 3  # QA fails before calling the agent if [agents.qa] max_images can't cover it
# length_tolerance_s = 5.0   # the Director's reels must be --length +- this
```

In `docs/superpowers/specs/2026-10-18-editz-design.md`, replace:

```markdown
Turn a folder of Insta360 X5 360° footage into finished short-form vertical videos (Instagram Reels, YouTube Shorts, TikTok) with minimal manual work. editz is platform-neutral: one 9:16 master is built to fit every target, and per-platform presets handle the differences. A loop of specialised AI subagents finds interesting moments, plans the edit, frames the shots, grades, and QA-checks the result. Deterministic tools do the media work: Insta360 MediaSDK for stitching and cleanup, and ffmpeg for reframing, grading, composing, and export.
```

with:

```markdown
Turn a folder of Insta360 X5 360° footage into finished short-form videos (Instagram Reels, YouTube Shorts, TikTok, and from the same edit 16:9, 4:5, 1:1 or any other format) with minimal manual work. editz is platform-neutral: the edit is made once, 9:16 by default; each output format gets its own reframe, captions and safe zones, and per-(platform, format) presets handle the differences. A loop of specialised AI subagents finds interesting moments, plans the edit, frames the shots, grades, and QA-checks the result. Deterministic tools do the media work: Insta360 MediaSDK for stitching and cleanup, and ffmpeg for reframing, grading, composing, and export.
```

Then replace:

```markdown
- `--platforms reels,shorts,tiktok` (default: all three) picks which exports to write; the edit itself is shared. `--platform <name>` optimises the edit for one platform (its safe zone, its duration cap).
- The Director keeps the reel within the shortest duration cap among the selected platforms (the 30 s default is under all of them).

### Multiple reels
```

with:

```markdown
- `--platforms reels,shorts,tiktok` (default: all three) picks which exports to write; the edit itself is shared. `--platform <name>` optimises the edit for one platform (its safe zone, its duration cap).
- The Director keeps the reel within the shortest duration cap among the selected platforms (the 30 s default is under all of them).
- **Output formats (Plan 5).** `plan.json` has `aspect` (default `"9:16"`, the format the edit is composed for) and optional `formats` (more formats from the same edit); `editz run --aspects 9:16,16:9,4:5` sets them, `[output] default_aspect` is the default for new plans, `[output.sizes]` holds each format's size (9:16 1080×1920, 16:9 1920×1080, 4:5 1080×1350, 1:1 1080×1080, 4:3 1440×1080; another W:H gets a 1080 short side). A platform lists the formats it takes and a safe zone per format: `reels`/`shorts`/`tiktok` 9:16, `youtube` 16:9 (15 min, 384 kbps audio), `feed` 4:5 + 1:1 (140 s), `master` any format (60 min). Safe zones outside 9:16 are estimates from SMPTE ST 2046-1's 90% title-safe area. A camera keyframe's `fov` is the horizontal field of a 9:16 frame; every format keeps that frame's vertical field (h_fov = 2·atan(tan(v/2)·W/H), capped at 120°), and `camera.json` may give a format its own keyframes (`overrides`) when the shared path loses a subject (editz checks that with the tracks). Text sizes scale with each format's short side. Each format has its own reframe and compose generations and fingerprints, so adding or changing one format leaves the others' files untouched; export writes one file per (platform, format) and fails rather than publish a subset.

### Multiple reels
```

Then replace:

```markdown
| `editz reframe` | Mac | ffmpeg `v360=e:flat` driven by a sendcmd script from `camera.json` (eased, smoothed) → 1080×1920 clips |
```

with:

```markdown
| `editz reframe` | Mac | ffmpeg `v360=e:flat` driven by a sendcmd script from `camera.json` (eased, smoothed) → clips per output format (1080×1920 for 9:16; `--aspects` picks formats) |
```

Then replace:

```markdown
| `editz export` | Mac | One file per selected platform from its `[platforms.<name>]` preset (default 1080×1920, H.264 High, source frame rate (25 fps for the X5; 30 optional), ~12 Mbps, AAC 48 kHz, `+faststart`) → `final/<platform>.mp4` + `final/<platform>_silent.mp4` + `final/audio_cue.txt` |
| `editz run [--from <stage>] [--auto] [--length 30] [--reels 1] [--use <glob>] [--must <file>[@in-out]] [--look <name>] [--font <display>[,<body>]] [--captions <mode>] [--music <name>] [--platforms <list>] [--platform <name>]` | Mac | Run the orchestrator end to end; target reel length in seconds (default 30) and number of reels (default 1) |
```

with:

```markdown
| `editz export` | Mac | One file per selected (platform, format) from its `[platforms.<name>]` preset (the format's size, H.264 High, source frame rate (25 fps for the X5; 30 optional), ~12 Mbps, AAC 48 kHz, `+faststart`) → `final/<platform>[-<format>].mp4` + `_silent` twins + `final/audio_cue.txt` |
| `editz run [--from <stage>] [--auto] [--length 30] [--reels 1] [--use <glob>] [--must <file>[@in-out]] [--look <name>] [--font <display>[,<body>]] [--captions <mode>] [--music <name>] [--platforms <list>] [--platform <name>] [--aspects <list>]` | Mac | Run the orchestrator end to end; target reel length in seconds (default 30) and number of reels (default 1) |
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_reel_sample.py -q`

Expected: PASS (`5 skipped`)

- [ ] **Step 5: Run the real sample once (local only, not in CI)**

Run: `EDITZ_SAMPLE_INSV=~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv EDITZ_SAMPLE_OUT=/tmp/editz-formats uv run pytest tests/test_reel_sample.py -k "ffmpeg_frames or three_formats" -v`

Expected: `3 passed` (about 4 minutes on an M4 Pro): five conforming files (reels/shorts/tiktok 1080×1920,
youtube 1920×1080, feed 1080×1350) in `/tmp/editz-formats`. Look at one frame of each: the rider fills the same
height in 9:16 and 4:5, 16:9 shows more road, and the hook sits clear of the rider in each. Never copy the sample
or its outputs into the repo.

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q`

Expected: PASS (`995 passed, 19 skipped`)

- [ ] **Step 7: Commit**

```bash
git add README.md config.toml docs/superpowers/specs/2026-10-18-editz-design.md tests/test_reel_sample.py
git commit -m "docs: output formats in README, spec and config.toml; real-sample run in three formats"
```

---

### Task 13: Rebase onto Plan 4 (bindings) and carry the formats through call files

Tasks 1–12 are anchored on `main` @ 2afb502: execute them on a branch from there, then rebase that branch onto
`main` with Plan 4 merged and do this task (the code below is checked against Plan 4's implementation, `plan-4`
@ 59d010f). Plan 4 makes every agent call data: a `Binding`
(kind + JSON params) rebuilds a stage's tools and checks in any process, and the call file's `scope` reopens the
run in `editz mcp-serve`. So the formats must travel in that data, and the Cameraman's format rules must live in
its binder, not in a closure of `run_cameraman`.

**Files (the resolved result, from Plan 4's version of each file):**
- Modify: `editz/agents/context.py`
- Modify: `editz/agents/served.py`
- Modify: `editz/agents/cameraman.py`
- Modify: `editz/agents/qa.py`
- Modify: `editz/agents/tools.py`
- Modify: `editz/agents/orchestrator.py`
- Modify: `editz/cli_agents.py`
- Modify: `editz/agents/defs.py`
- Modify: `README.md`
- Create: `tests/test_agents_formats_mcp.py` (test)

- [ ] **Step 1: Rebase and resolve**

`git rebase main` (with Plan 4 merged). Conflicts, and how they resolve (the full edits follow):
- `editz/agents/tools.py`: keep Plan 4's `_tool("stitched_view", DOCS["stitched_view"], ...)` and put Plan 5's
  description into `DOCS["stitched_view"]`.
- `editz/agents/cameraman.py`: take Plan 4's file (run_cameraman + `bind_cameraman`) and add the format rules to the
  binder: params carry `formats` (the reel's own format first), the binder sets `tctx.aspect`, passes `formats` to
  `stitched_view_tool`, and its `check` holds the overrides and framing checks.
- `editz/agents/qa.py`: Plan 4's `ctx.bound(... Binding("qa", ...))` with Plan 5's per-format content and qa.json
  `drafts`; `bind_qa` unchanged.
- `editz/agents/orchestrator.py`: keep Plan 4's `if had: self.revisions.done(...)` and add `SAME_EDIT` after it.
- `editz/cli_agents.py`: keep Plan 4's `--runner/--resume/--override-options` and add `--aspects`; `--resume`
  carries the formats (`saved_flags`, `_same`, `resumed`).
- `README.md`: keep Plan 4's runner table and add Plan 5's formats section and roadmap row.
- `tests/agentfix.py` merges cleanly (Plan 4's `runner = "sdk"` next to Plan 5's `[output.sizes]`).
Integration edits on top: `RunOptions.to_json` gains `aspects` (`from_json` reads it back; older files mean 9:16);
`RunContext.scope()` gains `aspects` and `outputs`, `reopen()` takes them (absent: 9:16 with the run's
platforms), and one `tool_context()` builds the `ToolContext` for both `tools()` and `ServedCall`;
`defs.WHAT["cameraman"]` no longer says 9:16. Each step below gives the resolved file as edits to **Plan 4's
version** of it.

**If `main` also has the NumPy beats backend (PR #40)** by then: `beats_for` takes the backend explicitly.
`compose.prepare()` (Task 8) must pass it from the run's config (`cfg.music.beat_backend`, never a module global),
like every other `beats_for` caller; Plan 4's call files already carry the whole config in `scope["config"]`, so
a reopened `editz mcp-serve` context sees the same backend. Re-run the B-NP1 scenario after the rebase: with
`[music] beat_backend = "librosa"` and librosa not installed, `editz compose` (and so `compose_current`, i.e. a
resumed `editz run`) and the Director's `beats` tool through a reopened MCP call must fail with the clear
"librosa is not installed" error, never fall back silently. Add those two tests next to PR #40's own
(`tests/test_beats*.py`) and to `tests/test_agents_formats_mcp.py`.

- [ ] **Step 2: `editz/agents/context.py`**

In `editz/agents/context.py`, replace:

```python
from editz.platforms import PlatformError, select_platforms
```

with:

```python
from editz.platforms import PlatformError, select_outputs, shortest_cap
```

Then replace:

```python
    platforms: str | None = None
    platform: str | None = None

    def to_json(self) -> dict:
```

with:

```python
    platforms: str | None = None
    platform: str | None = None
    aspects: list[str] = field(default_factory=list)  # output formats, first = the one composed for (Plan 5)

    def to_json(self) -> dict:
```

Then replace:

```python
                "music": self.music, "platforms": self.platforms, "platform": self.platform}
```

with:

```python
                "music": self.music, "platforms": self.platforms, "platform": self.platform,
                "aspects": list(self.aspects)}
```

Then replace:

```python
    platforms: list[str] = field(default_factory=list)
```

with:

```python
    platforms: list[str] = field(default_factory=list)  # every selected platform, in order
    aspects: list[str] = field(default_factory=list)  # --aspects, else [output] default_aspect
    outputs: dict[str, list[str]] = field(default_factory=dict)  # format -> its platforms
```

Then replace:

```python
            ctx.platforms = select_platforms(cfg, opts.platforms, opts.platform)
```

with:

```python
            ctx.aspects = list(opts.aspects) or [cfg.output.default_aspect]
            ctx.outputs = select_outputs(cfg, ctx.aspects, opts.platforms, opts.platform)
            ctx.platforms = list(dict.fromkeys(n for names in ctx.outputs.values() for n in names))
```

Then replace:

```python
        """The shortest duration cap among the selected platforms."""
        return min(self.cfg.platforms[n].max_duration_s for n in self.platforms)
```

with:

```python
        """The shortest duration cap among the selected (format, platform) pairs."""
        return shortest_cap(self.cfg, self.outputs) if self.outputs else min(
            self.cfg.platforms[n].max_duration_s for n in self.platforms)
```

Then replace:

```python
               platforms: list[str]) -> "RunContext":
        """The run a call file belongs to, in another process (`editz mcp-serve`): no runner, no ledger."""
        return cls(project, cfg, opts, None, None, run_dir, list(sources), list(platforms))

    def scope(self) -> dict:
        """What reopen() needs, as JSON: written into every call file (editz/agents/callfile.py)."""
        return {"project": str(self.project.root), "run_dir": str(self.run_dir),
                "config": self.cfg.model_dump(mode="json"), "options": self.opts.to_json(),
                "sources": list(self.sources), "platforms": list(self.platforms)}

    def agent(self, name: str) -> AgentConfig:
        return getattr(self.cfg.agents, name)

    def tools(self, budget: ImageBudget) -> ToolContext:
        self._tool_sets += 1  # one folder per tool set: file counters restart per set, so nothing is overwritten
        return ToolContext(self.project, self.cfg, self.run_dir / "tools" / f"{self._tool_sets:03d}", budget,
                           list(self.platforms))
```

with:

```python
               platforms: list[str], aspects: list[str] | None = None,
               outputs: dict[str, list[str]] | None = None) -> "RunContext":
        """The run a call file belongs to, in another process (`editz mcp-serve`): no runner, no ledger. A call
        file written before Plan 5 has no aspects/outputs: 9:16 with the run's platforms."""
        aspects = list(aspects or [cfg.output.default_aspect])
        outputs = {a: list(n) for a, n in (outputs or {aspects[0]: list(platforms)}).items()}
        return cls(project, cfg, opts, None, None, run_dir, list(sources), list(platforms), aspects, outputs)

    def scope(self) -> dict:
        """What reopen() needs, as JSON: written into every call file (editz/agents/callfile.py)."""
        return {"project": str(self.project.root), "run_dir": str(self.run_dir),
                "config": self.cfg.model_dump(mode="json"), "options": self.opts.to_json(),
                "sources": list(self.sources), "platforms": list(self.platforms),
                "aspects": list(self.aspects), "outputs": {a: list(n) for a, n in self.outputs.items()}}

    def tool_context(self, out_dir: Path, budget: ImageBudget) -> ToolContext:
        """Tools see the run's own format and its platforms (Plan 5); the same in-process and in mcp-serve."""
        main = self.aspects[0] if self.aspects else self.cfg.output.default_aspect
        return ToolContext(self.project, self.cfg, out_dir, budget, list(self.outputs.get(main, self.platforms)),
                           main)

    def agent(self, name: str) -> AgentConfig:
        return getattr(self.cfg.agents, name)

    def tools(self, budget: ImageBudget) -> ToolContext:
        self._tool_sets += 1  # one folder per tool set: file counters restart per set, so nothing is overwritten
        return self.tool_context(self.run_dir / "tools" / f"{self._tool_sets:03d}", budget)
```

- [ ] **Step 3: `editz/agents/served.py`**

In `editz/agents/served.py`, replace:

```python
from editz.agents.runner import SUBMIT, ImageBudget, Submission, ToolResult, ToolSpec
from editz.agents.tools import ToolContext
from editz.config import Config
```

with:

```python
from editz.agents.runner import SUBMIT, ImageBudget, Submission, ToolResult, ToolSpec
from editz.config import Config
```

Then replace:

```python
                             sc["platforms"])
```

with:

```python
                             sc["platforms"], sc.get("aspects"), sc.get("outputs"))
```

Then replace:

```python
        tctx = ToolContext(self.ctx.project, self.ctx.cfg, workdir / "tools" / f"session-{self.cf.session}",
                           self.budget, list(self.ctx.platforms))
```

with:

```python
        tctx = self.ctx.tool_context(workdir / "tools" / f"session-{self.cf.session}", self.budget)
```

- [ ] **Step 4: `editz/agents/cameraman.py`**

In `editz/agents/cameraman.py`, replace:

```python
measured_on, stabilization and track fields from the stitched entry and its track file."""
```

with:

```python
measured_on, stabilization and track fields from the stitched entry and its track file.

Output formats (Plan 5): one path frames every format of the reel (editz.camera.lens adapts it). The binder's
check refuses a path that loses a tracked subject in another format for more than framing.LOST_LIMIT of a clip
(editz.framing) until the clip gives that format `overrides` keyframes. The reel's own format and its other
formats travel in the binding params, so `editz mcp-serve` rebuilds the same tools and checks."""
```

Then replace:

```python
from editz.fsutil import read_json
from editz.reel import reel_dir
from editz.track import TrackFile

HELP = "Submit one camera path per clip: {clips: [{clip, keyframes, smoothing_s, subjects, reason}], notes}."
```

with:

```python
from editz.framing import LOST_LIMIT, lost_subjects
from editz.fsutil import read_json
from editz.reel import reel_dir
from editz.track import TrackFile

HELP = ("Submit one camera path per clip: {clips: [{clip, keyframes, smoothing_s, subjects, overrides, reason}], "
        "notes}.")
```

Then replace:

```python
    content = [task(f"Frame the {len(plan.clips)} clips of reel {reel}. Each clip has an equirect overview of its "
                    "stitched frames at mid-clip."), untrusted("clips", clips_data)]
```

with:

```python
    formats = plan.outputs()
    others = (f" The reel is made in {plan.aspect} (frame for it) and also in {', '.join(formats[1:])}: editz adapts "
              "your path to them; check them with stitched_view and give `overrides` only for a format that "
              "loses the subject.") if len(formats) > 1 else ""
    content = [task(f"Frame the {len(plan.clips)} clips of reel {reel}. Each clip has an equirect overview of its "
                    "stitched frames at mid-clip." + others), untrusted("clips", clips_data)]
```

Then replace:

```python
                                for k, v in stabilization.items()}}
```

with:

```python
                                for k, v in stabilization.items()},
              "formats": formats}  # Plan 5: the reel's own format first
```

Then replace:

```python
              for k, rel in params["tracks"].items()}
    stabilization = params["stabilization"]

    def make_path(x) -> CameraPath:
```

with:

```python
              for k, rel in params["tracks"].items()}
    stabilization = params["stabilization"]
    formats = params.get("formats") or [ctx.cfg.output.default_aspect]
    tctx.aspect = formats[0]  # stitched_view's default format: the one this reel is composed for

    def make_path(x) -> CameraPath:
```

Then replace:

```python
                          track=tr.rel if tr else None, subjects=x.subjects if tr else None)
```

with:

```python
                          track=tr.rel if tr else None, subjects=x.subjects if tr else None,
                          overrides=x.overrides)
```

Then replace:

```python
            try:  # the exact model that gets saved: its own rules (increasing t, ...) are the agent's to fix
                make_path(x)
            except ValidationError as e:
                errors += [f"clip {x.clip}: {m}" for m in errors_of(e)]
```

with:

```python
            if extra := sorted(set(x.overrides) - set(formats[1:])):
                errors.append(f"clip {x.clip}: overrides {extra} are not other formats of this reel ({formats[1:]})")
            try:  # the exact model that gets saved: its own rules (increasing t, ...) are the agent's to fix
                path = make_path(x)
            except ValidationError as e:
                errors += [f"clip {x.clip}: {m}" for m in errors_of(e)]
                continue
            if x.clip in tracks and len(formats) > 1:
                sc, tr = stitched[x.clip], tracks[x.clip].file
                chosen = [t for t in tr.tracks if path.subjects is None or t.id in path.subjects]
                times = [(sc.f0 + k) / sc.fps for k in range(sc.f1 - sc.f0)]
                for fmt in formats[1:]:
                    errors += [lost.message() for lost in lost_subjects(
                        x.clip, path, chosen, tr.fps, times, sc.fps, formats[0], ctx.cfg.output.size(formats[0]), fmt,
                        ctx.cfg.output.size(fmt), ctx.cfg.reframe.angle_step) if lost.share > LOST_LIMIT]
```

Then replace:

```python
    tools = [stitched_view_tool(tctx, stitched), track_query_tool(tctx, {k: v.file for k, v in tracks.items()})]
```

with:

```python
    tools = [stitched_view_tool(tctx, stitched, formats),
             track_query_tool(tctx, {k: v.file for k, v in tracks.items()})]
```

- [ ] **Step 5: `editz/agents/qa.py`**

In `editz/agents/qa.py`, replace:

```python
overlap and contrast; those become automatic issues, so QA can't pass a draft that fails them."""
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.schemas import QAIssue, QAOutput
from editz.agents.stills import sample_video
from editz.compose import load_draft
from editz.edit import ReelPlan
from editz.fsutil import write_json
```

with:

```python
overlap and contrast; those become automatic issues, so QA can't pass a draft that fails them.

Output formats (Plan 5): QA sees every format's draft (the image budget split between them, frames labelled
with the format) and every format's automatic checks; a format's caption and framing problems name it
(QAIssue.aspect), and a subject a format loses (compose.json `framing`) goes back to the Cameraman."""
import json
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.runner import AgentFailed
from editz.agents.schemas import QAIssue, QAOutput
from editz.agents.stills import sample_video
from editz.aspects import slug
from editz.compose import load_draft
from editz.edit import ReelPlan
from editz.fsutil import read_json, write_json
```

Then replace:

```python
def static_issues(report: dict) -> list[QAIssue]:
    out = []
    if not report["beats"]["ok"]:
        off = [c for c in report["beats"]["cuts"] if c.get("off_frames") is None or abs(c["off_frames"]) > 1]
        out.append(QAIssue(stage="director", issue=f"cuts off the beat grid: {off}"))
    for name, fits in report.get("fits", {}).items():
        if not fits:
            out.append(QAIssue(stage="director", issue=f"{report['duration_s']}s is over the {name} duration cap"))
    if report["music"].get("short_by_s", 0) > 0:
        out.append(QAIssue(stage="director", issue=f"the track runs out {report['music']['short_by_s']}s early"))
```

with:

```python
def static_issues(report: dict, aspect: str | None = None) -> list[QAIssue]:
    """Issues compose already measured. `aspect`: another format's draft (its captions and framing only: the cuts
    and music are the same in every format)."""
    if aspect is not None:  # each format's own platforms have their own duration caps (feed: 140 s)
        out = [i.model_copy(update={"aspect": aspect}) for i in _cap_issues(report) + _caption_issues(report)]
        for lost in report.get("framing", []):
            out.append(QAIssue(stage="cameraman", clip=lost["clip"], aspect=aspect,
                               severity="major" if lost["major"] else "minor",
                               issue=f"subject #{lost['track']} ({lost['label']}) leaves the {aspect} frame in "
                                     f"{lost['frames']} of {lost['shown']} frames from {lost['first_t']}s (source); "
                                     f"give the clip overrides[\"{aspect}\"] keyframes"))
        return out
    out = []
    if not report["beats"]["ok"]:
        off = [c for c in report["beats"]["cuts"] if c.get("off_frames") is None or abs(c["off_frames"]) > 1]
        out.append(QAIssue(stage="director", issue=f"cuts off the beat grid: {off}"))
    out += _cap_issues(report)
    if report["music"].get("short_by_s", 0) > 0:
        out.append(QAIssue(stage="director", issue=f"the track runs out {report['music']['short_by_s']}s early"))
    return out + _caption_issues(report)


def _cap_issues(report: dict) -> list[QAIssue]:
    return [QAIssue(stage="director", issue=f"{report['duration_s']}s is over the {name} duration cap")
            for name, fits in report.get("fits", {}).items() if not fits]


def _caption_issues(report: dict) -> list[QAIssue]:
    out = []
```

Then replace:

```python
def qa_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "qa.json"


def run_qa(ctx: RunContext, reel: int, plan: ReelPlan) -> QAOutput:
    gen, report = load_draft(ctx.project, reel)
    a = ctx.agent("qa")
    frames = sample_video(gen / "draft.mp4", report["duration_s"], ctx.cfg.agents.qa_fps, ctx.cfg.agents.qa_width,
                          a.max_images, reel_dir(ctx.project, reel) / "qa" / "frames")
    auto_all = static_issues(report)
    auto = sorted(auto_all, key=lambda i: i.severity != "major")[:MAX_ISSUES - AGENT_SLOTS]
    content = [task(f"Check the draft of reel {reel} ({report['duration_s']}s). Frames are labelled with their "
                    "reel time."),
               untrusted("plan", {"clips": report["clips"], "cues": [c.model_dump(mode="json", exclude={"placed"})
                                                                      for c in plan.cues],
                                  "look": plan.look, "music": plan.music.model_dump(mode="json")}),
               untrusted("automatic_checks", {"issues": [i.model_dump(mode="json") for i in auto],
                                              "more_issues_not_shown": len(auto_all) - len(auto),
                                              "captions": [{k: v for k, v in c.items() if k in (
                                                  "role", "text", "start_s", "end_s", "x", "y", "size",
                                                  "inside_safe_zone", "subject_overlap", "contrast_ok")}
                                                  for c in report.get("captions", [])]})]
    content += [image(p, f"t={t:.2f}s") for t, p in frames]
    # the merged list is one QAOutput (at most MAX_ISSUES): the agent gets the rest
    params = {"ids": [c.id for c in plan.clips], "room": MAX_ISSUES - len(auto), "auto": len(auto)}
    req, _ = ctx.bound("qa", "qa", "qa", reel, content, Binding("qa", params), HELP)
    out = ctx.call(req)
    passed = out.passed and not any(i.severity == "major" for i in auto_all)
    merged = QAOutput(passed=passed, issues=[*auto, *out.issues], notes=out.notes)
    write_json(qa_path(ctx, reel), merged.model_dump(mode="json"))
```

with:

```python
class QABudget(AgentFailed):
    """The image budget can't show QA every format: fail before the call (never a text-only pass)."""


def frame_quotas(formats: list[str], main: str, max_images: int, minimum: int) -> dict[str, int]:
    """Images per format: an equal share, the remainder to the reel's own format; never under `minimum`."""
    share, extra = divmod(max_images, len(formats))
    if share < minimum:
        raise QABudget(f"QA needs at least {minimum} frames per format: {minimum * len(formats)} images for "
                       f"{len(formats)} formats ({', '.join(formats)}), but [agents.qa] max_images is {max_images}; "
                       "raise it or use fewer --aspects")
    return {f: share + (extra if f == main else 0) for f in formats}


def qa_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "qa.json"


def qa_current(ctx: RunContext, reel: int, plan: ReelPlan) -> bool:
    """qa.json is a valid verdict on EVERY current draft: a new format or a changed draft means QA again."""
    data = read_json(qa_path(ctx, reel))
    drafts = data.pop("drafts", None)
    QAOutput.model_validate_json(json.dumps(data))
    want = {fmt: load_draft(ctx.project, reel, fmt)[1]["fingerprint"] for fmt in plan.outputs()}
    return drafts == want


def qa_width(width: int, size: tuple[int, int]) -> int:
    """[agents] qa_width is the short side of a sampled frame: the frame's width for that short side."""
    w, h = size
    return max(2, round(width * w / min(w, h) / 2) * 2)


def restamp(ctx: RunContext, reel: int, plan: ReelPlan) -> None:
    """A look picked at checkpoint 2 re-composes the drafts; the person approved that change, so QA's verdict is
    kept and re-tied to the new drafts (Plan 3's rule: a look change re-runs compose only). Any other change to
    a draft still means QA again."""
    path = qa_path(ctx, reel)
    if path.is_file():
        data = read_json(path)
        data["drafts"] = {fmt: load_draft(ctx.project, reel, fmt)[1]["fingerprint"] for fmt in plan.outputs()}
        write_json(path, data)


def run_qa(ctx: RunContext, reel: int, plan: ReelPlan) -> QAOutput:
    formats = plan.outputs()
    drafts = {fmt: load_draft(ctx.project, reel, fmt) for fmt in formats}
    gen, report = drafts[plan.aspect]
    a = ctx.agent("qa")
    many = len(formats) > 1
    minimum = ctx.cfg.agents.qa_min_frames_per_format
    quotas = frame_quotas(formats, plan.aspect, a.max_images, minimum)
    frames = []
    for fmt, (fgen, frep) in drafts.items():
        folder = "frames" if fmt == plan.aspect else f"frames-{slug(fmt)}"
        width = qa_width(ctx.cfg.agents.qa_width, tuple(frep.get("size") or ctx.cfg.output.size(fmt)))
        # at least the minimum even when qa_fps is low (sample_video caps the rate at quota / duration), but never
        # faster than the draft itself (that would only repeat frames)
        fps = min(max(ctx.cfg.agents.qa_fps, (minimum + 0.5) / max(frep["duration_s"], 1e-3)),
                  float(frep.get("fps") or 240))
        got = sample_video(fgen / "draft.mp4", frep["duration_s"], fps, width, quotas[fmt],
                           reel_dir(ctx.project, reel) / "qa" / folder)
        if len(got) < minimum:  # what was actually decoded, not the allocation: never judge on fewer frames
            raise QABudget(f"only {len(got)} frame(s) could be sampled from the {fmt} draft ({frep['duration_s']}s); "
                           f"QA needs at least {minimum} per format ([agents] qa_min_frames_per_format)")
        frames += [(fmt, t, p) for t, p in got]
    auto_all = static_issues(report) + [i for fmt, (_, frep) in drafts.items() if fmt != plan.aspect
                                        for i in static_issues(frep, fmt)]
    auto = sorted(auto_all, key=lambda i: i.severity != "major")[:MAX_ISSUES - AGENT_SLOTS]
    which = f" in {len(formats)} formats ({', '.join(formats)}; frames are labelled with the format too)" if many \
        else ""
    content = [task(f"Check the draft of reel {reel} ({report['duration_s']}s){which}. Frames are labelled with "
                    "their reel time."),
               untrusted("plan", {"clips": report["clips"], "cues": [c.model_dump(mode="json", exclude={
                   "placed", "placements"}) for c in plan.cues], "look": plan.look,
                   "music": plan.music.model_dump(mode="json")}),
               untrusted("automatic_checks", {"issues": [i.model_dump(mode="json", exclude_none=True) for i in auto],
                                              "more_issues_not_shown": len(auto_all) - len(auto),
                                              "captions": [{**({"aspect": fmt} if many else {}),
                                                            **{k: v for k, v in c.items() if k in (
                                                                "role", "text", "start_s", "end_s", "x", "y", "size",
                                                                "inside_safe_zone", "subject_overlap", "contrast_ok")}}
                                                           for fmt, (_, frep) in drafts.items()
                                                           for c in frep.get("captions", [])]})]
    content += [image(p, f"[{fmt}] t={t:.2f}s" if many else f"t={t:.2f}s") for fmt, t, p in frames]
    # the merged list is one QAOutput (at most MAX_ISSUES): the agent gets the rest
    params = {"ids": [c.id for c in plan.clips], "room": MAX_ISSUES - len(auto), "auto": len(auto)}
    req, _ = ctx.bound("qa", "qa", "qa", reel, content, Binding("qa", params), HELP)
    out = ctx.call(req)
    passed = out.passed and not any(i.severity == "major" for i in auto_all)
    merged = QAOutput(passed=passed, issues=[*auto, *out.issues], notes=out.notes)
    write_json(qa_path(ctx, reel), {**merged.model_dump(mode="json"),
                                    "drafts": {fmt: frep.get("fingerprint") for fmt, (_, frep) in drafts.items()}})
```

- [ ] **Step 6: `editz/agents/tools.py`**

In `editz/agents/tools.py`, replace:

```python
from editz.beats import BeatsError, beats_for
```

with:

```python
from editz.aspects import DEFAULT_ASPECT, Aspect, fit_long
from editz.beats import BeatsError, beats_for
from editz.camera import lens
```

Then replace:

```python
    platforms: list[str] = field(default_factory=list)
```

with:

```python
    platforms: list[str] = field(default_factory=list)  # the platforms of `aspect`
    aspect: str = DEFAULT_ASPECT  # the reel's own output format (Plan 5)
```

Then replace:

```python
        zone = safe_zone_for(ctx.cfg, ctx.platforms)
        out = ctx.out("text")
        taken = False
        try:
            if not ctx.budget.take():
                report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                      size=(540, 960), render=False)
                return ToolResult(json.dumps({"note": "image budget used up: layout only", "items": report["items"]}))
            taken = True
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=(540, 960))
        except TextError as e:  # no libass: layout and contrast only
            if taken:  # refund only an image that was actually taken
                ctx.budget.left += 1
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=(540, 960), render=False)
```

with:

```python
        zone = safe_zone_for(ctx.cfg, ctx.platforms, ctx.aspect)
        size = fit_long(ctx.cfg.output.size(ctx.aspect), 960)  # 540x960 for 9:16
        out = ctx.out("text")
        taken = False
        try:
            if not ctx.budget.take():
                report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                      size=size, render=False, aspect=ctx.aspect)
                return ToolResult(json.dumps({"note": "image budget used up: layout only", "items": report["items"]}))
            taken = True
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=size, aspect=ctx.aspect)
        except TextError as e:  # no libass: layout and contrast only
            if taken:  # refund only an image that was actually taken
                ctx.budget.left += 1
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=size, render=False, aspect=ctx.aspect)
```

Then replace:

```python
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0


def stitched_view_tool(ctx: ToolContext, clips: dict[str, StitchedClip]) -> ToolSpec:
    def run(a: ViewArgs) -> ToolResult:
        clip = _lookup(clips, a.clip, "clip")
        if not ctx.budget.take():
            return _no_budget()
        out = ctx.out(f"view-{a.clip}")
        stitched_view(ctx.project, clip, a.t, a.yaw, a.pitch, a.fov, out)
        t = clip.frame_at(a.t) / clip.fps
        return _image(ctx, out, f"clip {a.clip} at {t:.2f}s yaw {a.yaw:g} pitch {a.pitch:g} fov {a.fov:g}",
                      {"t_used": round(t, 3)})
```

with:

```python
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0
    aspect: Aspect | None = None  # an output format of the reel (default: its own)


def stitched_view_tool(ctx: ToolContext, clips: dict[str, StitchedClip], formats: list[str] | None = None) -> ToolSpec:
    formats = formats or [ctx.aspect]

    def run(a: ViewArgs) -> ToolResult:
        clip = _lookup(clips, a.clip, "clip")
        fmt = a.aspect or ctx.aspect
        if fmt not in formats:
            raise ValueError(f"aspect {fmt} is not a format of this reel ({', '.join(formats)})")
        if not ctx.budget.take():
            return _no_budget()
        size = fit_long(ctx.cfg.output.size(fmt), 480)  # 270x480 for 9:16
        out = ctx.out(f"view-{a.clip}")
        stitched_view(ctx.project, clip, a.t, a.yaw, a.pitch, lens(a.fov, *size).h_fov, out, size=size)
        t = clip.frame_at(a.t) / clip.fps
        return _image(ctx, out, f"clip {a.clip} at {t:.2f}s yaw {a.yaw:g} pitch {a.pitch:g} fov {a.fov:g} in {fmt}",
                      {"t_used": round(t, 3)})
```

Then replace:

```python
    "stitched_view": "Render the 9:16 view a keyframe would show: clip id, source time t, yaw, pitch and "
                      "horizontal fov (stitched space).",
```

with:

```python
    "stitched_view": "Render the view a keyframe would show: clip id, source time t, yaw, pitch and fov (the "
                      "horizontal fov of a 9:16 frame, stitched space), in one of the reel's output formats (aspect, "
                      "default: the reel's own).",
```

- [ ] **Step 7: `editz/agents/orchestrator.py`**

In `editz/agents/orchestrator.py`, replace:

```python
from editz.compose import ComposeError, PlanProblem, load_draft, plan_digest, run_compose
```

with:

```python
from editz.aspects import fit_long
from editz.camera import lens, path_for
from editz.compose import ComposeError, PlanProblem, compose_current, load_draft, plan_digest, run_compose_all
```

Then replace:

```python
from editz.platforms import PlatformError, safe_zone_for
from editz.preview import PreviewError
from editz.probe import ProbeError, load_probe, run_probe
from editz.project import Project, ProjectError
from editz.proxy import ProxyError, run_proxy
from editz.raster import RasterError
from editz.reel import ReelError, camera_path, plan_path, reel_dir, resolve_clip
from editz.reframe import ReframeError, load_reframed, run_reframe
```

with:

```python
from editz.platforms import PlatformError, safe_zone_for, select_outputs
from editz.preview import PreviewError
from editz.probe import ProbeError, load_probe, run_probe
from editz.project import Project, ProjectError
from editz.proxy import ProxyError, run_proxy
from editz.raster import RasterError
from editz.reel import ReelError, camera_path, load_reel, plan_path, reel_dir, resolve_clip, resolve_reel
from editz.reframe import ReframeError, load_reframed, run_reframe_all
from editz.reframe import fingerprint as reframe_fingerprint
```

Then replace:

```python
from editz.vision import VisionMissing

PROJECT_STAGES = ("probe", "telemetry", "proxy", "candidates", "scout", "director", "checkpoint-1")
REEL_STAGES = ("colorist-base", "stitch-frames", "track", "cameraman", "reframe", "colorist-look", "compose", "qa",
```

with:

```python
from editz.vision import VisionMissing

SAME_EDIT = object()  # a stage result: the edit itself didn't change (Plan 5: only a new output format was made)
PROJECT_STAGES = ("probe", "telemetry", "proxy", "candidates", "scout", "director", "checkpoint-1")
REEL_STAGES = ("colorist-base", "stitch-frames", "track", "cameraman", "reframe", "colorist-look", "compose", "qa",
```

Then replace:

```python
    reframe: Callable = lambda p, n, c: run_reframe(p, n, c)
    compose: Callable = lambda p, n, c, mode, replace: run_compose(p, n, c, mode=mode, replace_text=replace)
```

with:

```python
    reframe: Callable = lambda p, n, c: run_reframe_all(p, n, c)  # every output format of the plan (Plan 5)
    compose: Callable = lambda p, n, c, mode, replace: run_compose_all(p, n, c, mode=mode, replace_text=replace)
```

Then replace:

```python
        done = []
        for r in reels:
            self.reel(r, rerun=r in todo or r in pending)
            done.append(r)
        return done
```

with:

```python
        self.sync_formats(reels)
        done = []
        for r in reels:
            self.reel(r, rerun=r in todo or r in pending)
            done.append(r)
        return done

    def sync_formats(self, reels: list[int]) -> None:
        """`--aspects` on a later run (Plan 5): an existing plan takes the run's formats, so a format can be added
        or dropped without redoing the edit (the formats it already has are reused by their own fingerprints).
        Its own format can't change here: that is a new edit (`--from director`). Without --aspects, a plan
        keeps the formats it has."""
        if not self.opts.aspects:
            return
        want = list(self.ctx.aspects)
        for r in reels:
            plan = self.guard("director", r, lambda r=r: self.plan(r))
            if plan.outputs() == want:
                continue
            if plan.aspect != want[0]:
                raise StageFailed("director", r, EditError(
                    f"reel {r} is composed for {plan.aspect}; --aspects must start with it (or redo the edit with "
                    "--from director)"))
            self.save_plan(plan.model_copy(update={"formats": want[1:]}))
            self.log(formats=r, aspects=want)
            self.console.say(f"  ~ reel {r}: formats now {', '.join(want)}")
```

Then replace:

```python
        still = proxy_still(self.project, first.source, first.in_s, yaw, pitch, out.with_name("hook-still.png"),
                            fov=70, size=(540, 960))
        try:
            catalog = load_font_catalog(fonts_root(self.cfg))
            spec = TextSpec("hook", hooks[0].text, find_family(catalog, plan.fonts.display), position="middle")
            text_preview(still, out, [spec], self.cfg, fonts_root(self.cfg),
                         safe_zone_for(self.cfg, self.ctx.platforms), self.ctx.platforms, size=(540, 960))
```

with:

```python
        size = fit_long(self.cfg.output.size(plan.aspect), 960)  # 540x960 for 9:16
        names = select_outputs(self.cfg, plan.outputs(), self.opts.platforms, self.opts.platform)[plan.aspect]
        still = proxy_still(self.project, first.source, first.in_s, yaw, pitch, out.with_name("hook-still.png"),
                            fov=lens(70, *size).h_fov, size=size)
        try:
            catalog = load_font_catalog(fonts_root(self.cfg))
            spec = TextSpec("hook", hooks[0].text, find_family(catalog, plan.fonts.display), position="middle")
            text_preview(still, out, [spec], self.cfg, fonts_root(self.cfg),
                         safe_zone_for(self.cfg, names, plan.aspect), names, size=size, aspect=plan.aspect)
```

Then replace:

```python
                self.revisions.done(f"{n}:{name}")
            ran = True
```

with:

```python
                self.revisions.done(f"{n}:{name}")
            if jump is SAME_EDIT:  # only new output formats were made: later stages still check their own state
                i += 1
                continue
            ran = True
```

Then replace:

```python
            if name == "reframe":
                gen, meta = load_reframed(self.project, n)
                return set(meta["clips"]) == ids and all(_nonempty(gen / m["file"]) for m in meta["clips"].values())
            if name == "colorist-look":
                if plan.look is None:
                    return False
                return _nonempty(cube_path(luts_root(self.cfg), plan.look))  # verifies the library entry too
            if name in ("compose", "qa", "checkpoint-2", "export"):
                gen, report = load_draft(self.project, n)
                if not _nonempty(gen / "draft.mp4") or report.get("plan_digest") != plan_digest(plan):
                    return False  # no draft, or one made from another plan
            if name == "qa":
                return QAOutput.model_validate_json(qa.qa_path(self.ctx, n).read_bytes()) is not None
            if name == "export":
                return export_current(self.project, n, self.cfg, self.opts.platforms, self.opts.platform) is not None
        except (EditError, ReframeError, ComposeError, ReelError, LibraryError, OSError, ValueError, KeyError):
            return False
```

with:

```python
            if name == "reframe":  # every output format (Plan 5): a missing or outdated one makes it run again
                for fmt in plan.outputs():
                    gen, meta = load_reframed(self.project, n, fmt)
                    if set(meta["clips"]) != ids or not all(_nonempty(gen / m["file"]) for m in meta["clips"].values()):
                        return False
                    if (meta["width"], meta["height"]) != self.cfg.output.size(fmt):  # [output.sizes] changed
                        return False
                return self.reframes_current(n)
            if name == "colorist-look":
                if plan.look is None:
                    return False
                return _nonempty(cube_path(luts_root(self.cfg), plan.look))  # verifies the library entry too
            if name in ("compose", "qa", "checkpoint-2", "export"):
                for fmt in plan.outputs():
                    gen, report = load_draft(self.project, n, fmt)
                    if not _nonempty(gen / "draft.mp4") or report.get("plan_digest") != plan_digest(plan):
                        return False  # a format without a draft, or one made from another plan
                    if not compose_current(self.project, n, self.cfg, fmt, self.opts.captions):
                        return False  # compose would make another draft now (resized, new zones, fonts, ...)
            if name == "qa":
                return qa.qa_current(self.ctx, n, plan)  # a verdict on every current draft (Plan 5)
            if name == "export":
                return export_current(self.project, n, self.cfg, self.opts.platforms, self.opts.platform) is not None
        except (EditError, ReframeError, ComposeError, ReelError, LibraryError, OSError, ValueError, KeyError):
            return False
        return True

    def reframes_current(self, n: int) -> bool:
        """Every format's reframed clips were made from the current stitched frames, camera path, size and
        [reframe] settings (the fingerprint reframe itself would compute)."""
        plan, camera = load_reel(self.project, n)
        for inp in resolve_reel(self.project, plan, camera):
            for fmt in plan.outputs():
                _, meta = load_reframed(self.project, n, fmt)
                want = reframe_fingerprint(inp, path_for(camera.clips[inp.clip.id], fmt), self.cfg.reframe,
                                           self.cfg.output.size(fmt))
                if meta["clips"][inp.clip.id]["fingerprint"] != want:
                    return False
```

Then replace:

```python
        self.step("reframe", n, lambda: self.engines.reframe(self.project, n, self.cfg) and None)
```

with:

```python
        plan = self.plan(n)
        done = self.step("reframe", n, lambda: self.engines.reframe(self.project, n, self.cfg))
        main = done.get(plan.aspect) if isinstance(done, dict) else None
        if main and all(c.reused for c in main):  # the reel's own format is unchanged: a format was added
            return SAME_EDIT
        return None
```

Then replace:

```python
                    f"- {i.issue}" + (f" (clip {i.clip})" if i.clip else "") +
                    (f" at {i.time_s:g}s" if i.time_s is not None else "") for i in mine), "qa_issues")
```

with:

```python
                    f"- {i.issue}" + (f" (clip {i.clip})" if i.clip else "") +
                    (f" in the {i.aspect} format" if i.aspect else "") +
                    (f" at {i.time_s:g}s" if i.time_s is not None else "") for i in mine), "qa_issues")
```

Then replace:

```python
        gen, report = load_draft(self.project, n)
        grade = colorist.load_grade(self.ctx, n)
        looks = [{"name": lk.name, "reason": lk.reason,
                  "still": str(self.project.root / lk.still) if lk.still else None} for lk in grade.looks]
        qa_file = qa.qa_path(self.ctx, n)
        issues = json.loads(qa_file.read_text())["issues"] if qa_file.is_file() else []
        return draft_page(self.project.root / "review" / f"reel-{n}.html", self.project.name, n, gen / "draft.mp4",
                          report, looks, grade.chosen, issues)
```

with:

```python
        plan = self.plan(n)
        gen, report = load_draft(self.project, n, plan.aspect)
        others = [(fmt, *load_draft(self.project, n, fmt)) for fmt in plan.formats]
        grade = colorist.load_grade(self.ctx, n)
        looks = [{"name": lk.name, "reason": lk.reason,
                  "still": str(self.project.root / lk.still) if lk.still else None} for lk in grade.looks]
        qa_file = qa.qa_path(self.ctx, n)
        issues = json.loads(qa_file.read_text())["issues"] if qa_file.is_file() else []
        return draft_page(self.project.root / "review" / f"reel-{n}.html", self.project.name, n, gen / "draft.mp4",
                          report, looks, grade.chosen, issues,
                          [(fmt, fgen / "draft.mp4", frep) for fmt, fgen, frep in others])
```

Then replace:

```python
                    return jump
                continue
```

with:

```python
                    return jump
                qa.restamp(self.ctx, n, self.plan(n))  # the person chose this look: QA's verdict carries over
                continue
```

- [ ] **Step 8: `editz/cli_agents.py`**

In `editz/cli_agents.py`, replace:

```python
from editz.cli_reel import parse_captions
```

with:

```python
from editz.aspects import parse_aspects
from editz.cli_reel import parse_captions, parse_formats
```

Then replace:

```python
            "platforms": o["platforms"], "platform": o["platform"], "auto": True if o["auto"] else None,
            "runner": saved.get("runner"), "budget_usd": saved.get("budget_usd")}
```

with:

```python
            "platforms": o["platforms"], "platform": o["platform"], "auto": True if o["auto"] else None,
            "aspects": ",".join(o.get("aspects") or []) or None,
            "runner": saved.get("runner"), "budget_usd": saved.get("budget_usd")}
```

Then replace:

```python
        return b is not None and _font(a) == _font(b)
    return a == b
```

with:

```python
        return b is not None and _font(a) == _font(b)
    if key == "aspects":  # "9:16, 16:9" and "9:16,16:9" are the same formats
        return b is not None and parse_aspects(a) == parse_aspects(b)
    return a == b
```

Then replace:

```python
                                                   "given now replace the saved ones.")] = False,
) -> None:
```

with:

```python
                                                   "given now replace the saved ones.")] = False,
    aspects: Annotated[str | None, typer.Option("--aspects", help="Output formats, e.g. 9:16,16:9,4:5; the first is "
                                                "the one composed for (default: [output] default_aspect).")] = None,
) -> None:
```

Then replace:

```python
                 "auto": True if auto else None, "runner": runner, "budget_usd": budget_usd}
        r = resumed(project, given, override_options)
        length, reels, use, must, look, font, captions = (r["length"], r["reels"], r["use"], r["must"], r["look"],
                                                          r["font"], r["captions"])
        music, platforms, platform, auto = r["music"], r["platforms"], r["platform"], bool(r["auto"])
        runner, budget_usd = r["runner"], r["budget_usd"]
    if budget_usd is not None:
        cfg = cfg.model_copy(update={"agents": cfg.agents.model_copy(update={"max_usd_per_run": budget_usd})})
    opts = _options(cfg, project, from_stage, auto, length, reels, use, must, look, font, captions, music,
                    platforms, platform)
    resume_cmd = resume_command(project.name)
```

with:

```python
                 "auto": True if auto else None, "runner": runner, "budget_usd": budget_usd, "aspects": aspects}
        r = resumed(project, given, override_options)
        length, reels, use, must, look, font, captions = (r["length"], r["reels"], r["use"], r["must"], r["look"],
                                                          r["font"], r["captions"])
        music, platforms, platform, auto = r["music"], r["platforms"], r["platform"], bool(r["auto"])
        runner, budget_usd, aspects = r["runner"], r["budget_usd"], r["aspects"]
    if budget_usd is not None:
        cfg = cfg.model_copy(update={"agents": cfg.agents.model_copy(update={"max_usd_per_run": budget_usd})})
    opts = _options(cfg, project, from_stage, auto, length, reels, use, must, look, font, captions, music,
                    platforms, platform)
    resume_cmd = resume_command(project.name)
    opts.aspects = parse_formats(aspects, None) or []  # Plan 5
```

- [ ] **Step 9: `editz/agents/defs.py`**

In `editz/agents/defs.py`, replace:

```python
        "cameraman": "frames each clip's 9:16 view inside the stitched 360° frames",
```

with:

```python
        "cameraman": "frames each clip inside the stitched 360° frames (9:16 by default, every output format)",
```

- [ ] **Step 10: `README.md`**

In `README.md`, replace:

```markdown
Turn Insta360 X5 360° footage into ready-to-post short-form vertical video: Instagram Reels, YouTube Shorts and TikTok from one edit.

A team of Claude subagents works over a deterministic media CLI:

- **Scout** finds the interesting moments.
- **Director** plans a beat-synced 30 s edit with hook text and captions.
- **Colorist** grades the clips and saves each look as a reusable `.cube` LUT.
- **Cameraman** frames the 9:16 shot inside the 360° sphere.
```

with:

```markdown
Turn Insta360 X5 360° footage into ready-to-post short-form video: Instagram Reels, YouTube Shorts and TikTok from one edit, in 9:16 by default and in 16:9, 4:5, 1:1, 4:3 or any W:H from the same edit.

A team of Claude subagents works over a deterministic media CLI:

- **Scout** finds the interesting moments.
- **Director** plans a beat-synced 30 s edit with hook text and captions.
- **Colorist** grades the clips and saves each look as a reusable `.cube` LUT.
- **Cameraman** frames the shot inside the 360° sphere (9:16 by default; every other format follows the same path).
```

Then replace:

````markdown
uv run editz reframe trip --reel 1                  # stitched frames + camera.json → 9:16 clips
uv run editz compose trip --reel 1                  # speed ramps, look, captions (libass), music → draft.mp4
uv run editz export trip --reel 1 --platforms reels,shorts,tiktok
```
````

with:

````markdown
uv run editz reframe trip --reel 1                  # stitched frames + camera.json → clips in each format
uv run editz compose trip --reel 1                  # speed ramps, look, captions (libass), music → draft.mp4
uv run editz export trip --reel 1 --platforms reels,shorts,tiktok
uv run editz export trip --reel 1 --aspects 16:9    # just one of the plan's formats (plan.json "formats")
```

Output formats: 9:16 (1080×1920) is the default. A plan can add others (`"formats": ["16:9", "4:5"]`, or
`editz run --aspects 9:16,16:9,4:5`); each is reframed, captioned and exported on its own, from the same edit:

| Format | Size | Exported for (default) |
| --- | --- | --- |
| 9:16 | 1080×1920 | `reels`, `shorts`, `tiktok` |
| 16:9 | 1920×1080 | `youtube` (`youtube.mp4`) |
| 4:5, 1:1 | 1080×1350, 1080×1080 | `feed` (`feed.mp4`, `feed-1x1.mp4`) |
| 4:3, any W:H | 1440×1080, short side 1080 | `master` (`master-4x3.mp4`) |

Sizes live in `[output.sizes]`; each platform lists the formats it takes and a safe zone per format. A camera
keyframe's `fov` is the horizontal field of a 9:16 frame: other formats keep its vertical field (16:9 is capped
at 120° wide), and `camera.json` may give a format its own keyframes (`overrides`).
````

Then replace:

```markdown
uv run editz run trip --runner codex --auto --reels 3 --length 25 --platforms reels,shorts
uv run editz run trip --from cameraman  # redo from a stage (finished stages are skipped otherwise)
```

with:

```markdown
uv run editz run trip --runner codex --auto --reels 3 --length 25 --platforms reels,shorts
uv run editz run trip --aspects 9:16,16:9,4:5      # one edit, three formats (add one later the same way)
uv run editz run trip --from cameraman  # redo from a stage (finished stages are skipped otherwise)
```

Then replace:

```markdown
| 4 | Agents without an API key: `claude-code`, `codex` and `interactive` runners, `editz mcp-serve`, `/editz-reel` | planned |

## Notes

- The Insta360 SDK binaries and headers are proprietary and are **not** in this repo. `scripts/vendor-sdks.sh` extracts them locally from your own SDK download.
- Platforms: one 9:16 master keeps text inside every selected platform's safe zone, and `export` writes one file per platform from presets in `config.toml`.
- Music: editz cuts to whatever is in `music/`. Each export also comes as a silent version plus an audio cue, so you can attach a trending sound inside the app.
```

with:

```markdown
| 4 | Agents without an API key: `claude-code`, `codex` and `interactive` runners, `editz mcp-serve`, `/editz-reel` | planned |
| 5 | Output formats: 9:16 default, 16:9, 4:5, 1:1, 4:3, custom W:H from one edit | ✅ done (9:16 + 16:9 + 4:5 from one real X5 edit) |

## Notes

- The Insta360 SDK binaries and headers are proprietary and are **not** in this repo. `scripts/vendor-sdks.sh` extracts them locally from your own SDK download.
- Platforms: each output format keeps its text inside every selected platform's safe zone for that format, and `export` writes one file per (platform, format) from presets in `config.toml`.
- Music: editz cuts to whatever is in `music/`. Each export also comes as a silent version plus an audio cue, so you can attach a trending sound inside the app.
```

- [ ] **Step 11: Acceptance tests: `tests/test_agents_formats_mcp.py`**

Create `tests/test_agents_formats_mcp.py`:

```python
"""Plan 5 on Plan 4's bindings: a reel's formats travel in the call file, so `editz mcp-serve` rebuilds exactly
the Cameraman's tools and checks (a landscape reel with a portrait extra format)."""
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from agentfix import context, copy_template, director_plan, fake_stitch, fake_track, template  # noqa: E402
from mcpfix import LoopbackRunner  # noqa: E402
from media import SID, needs_ffmpeg  # noqa: E402

from editz.agents.cameraman import ClipTrack, run_cameraman  # noqa: E402
from editz.agents.callfile import read_call  # noqa: E402
from editz.agents.runner import FakeRunner, FakeStep  # noqa: E402
from editz.agents.served import ServedCall  # noqa: E402
from editz.agents.stills import StitchedClip  # noqa: E402
from editz.config import OutputConfig  # noqa: E402
from editz.edit import ReelPlan  # noqa: E402
from editz.stitch import StitchJob, StitchParams  # noqa: E402
from editz.track import stitched_input  # noqa: E402

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _setup(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = cfg.model_copy(update={"output": OutputConfig(sizes={"9:16": "216x384", "16:9": "384x216"})})
    plan = ReelPlan.model_validate_json(json.dumps({**director_plan(project, cfg), "aspect": "16:9",
                                                    "formats": ["9:16"]}))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched, tracks = {}, {}
    for c, r in zip(plan.clips, results):
        stitched[c.id] = StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
        tf, path = fake_track()(project, stitched_input(project, r["key"]), cfg, c.in_s, c.out_s)
        tracks[c.id] = ClipTrack(tf, str(path.relative_to(project.root)))
    return project, cfg, plan, stitched, tracks


def _script(plan):
    """Look 40 degrees off the subject: inside 16:9 (+-60), outside the 9:16 extra (+-35); then fix 9:16."""
    a = plan.clips[0]
    shared = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 40.0, "pitch": 0.0}]} for c in plan.clips]}
    fixed = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 40.0, "pitch": 0.0}],
                        "overrides": {"9:16": [{"t": c.in_s, "yaw": 0.0, "pitch": 0.0}]}} for c in plan.clips]}
    return lambda call: [FakeStep("stitched_view", {"clip": "a", "t": a.in_s, "yaw": 40.0, "pitch": 0.0}),
                         FakeStep("submit_result", shared), FakeStep("submit_result", fixed)]


def _text(result) -> str:
    """A tool result's text, in-process (ToolResult) or over MCP (CallToolResult)."""
    if hasattr(result, "text"):
        return result.text
    return "".join(c.text for c in result.content if getattr(c, "type", "") == "text")


def test_formats_rebuild_the_same_cameraman_over_mcp(tmp_path: Path, built: Path):
    project, cfg, plan, stitched, tracks = _setup(tmp_path, built)
    aspects = ["16:9", "9:16"]
    fake = FakeRunner({"cameraman": [_script(plan)]})
    loop = LoopbackRunner({"cameraman": [_script(plan)]})
    here = run_cameraman(context(project, cfg, fake, platforms=None, aspects=aspects), 1, plan, stitched, tracks,
                         {}, [])
    there = run_cameraman(context(project, cfg, loop, platforms=None, aspects=aspects), 1, plan, stitched, tracks,
                          {}, [])
    assert here == there and [k.yaw for k in there.clips["a"].overrides["9:16"]] == [0.0]
    here_text, there_text = _text(fake.results[0][1]), _text(loop.results[0][1])  # MCP wraps it as untrusted JSON
    problems = [line for line in here_text.splitlines() if line.startswith("- clip ")]
    assert len(problems) == 3 and all("leaves the 9:16 frame" in m for m in problems)
    assert all(json.dumps(m)[1:-1] in there_text for m in problems)
    assert fake.results[0][0].images[0].label.endswith("in 16:9")  # the reel's own format is the view's default

    workdir = next(p.parent for p in (project.root / "runs").rglob("call.json"))
    cf = read_call(workdir)
    assert cf.scope["aspects"] == aspects and cf.scope["outputs"] == {"16:9": ["youtube"], "9:16": ["reels", "shorts",
                                                                                                    "tiktok"]}
    assert cf.binding["params"]["formats"] == ["16:9", "9:16"]
    served = ServedCall(workdir, cf)
    assert (served.ctx.aspects, served.ctx.outputs) == (aspects, cf.scope["outputs"])
    view = served.tools["stitched_view"]
    assert "aspect" in view.input_schema["properties"]


def test_a_call_file_from_before_plan_5_reopens_as_9x16(tmp_path: Path, built: Path):
    from editz.agents.context import RunContext, RunOptions
    project, cfg = copy_template(built, tmp_path)
    ctx = RunContext.reopen(project, cfg, RunOptions.from_json({"length_s": 6.0, "reels": 1, "auto": True,
                                                                "from_stage": None, "use": [], "must": [],
                                                                "look": None, "font": None, "captions": None,
                                                                "music": None, "platforms": "reels",
                                                                "platform": None}),
                            tmp_path, [SID], ["reels"])
    assert (ctx.aspects, ctx.outputs, ctx.opts.aspects) == (["9:16"], {"9:16": ["reels"]}, [])
    assert ctx.tool_context(tmp_path / "t", None).aspect == "9:16"


def test_resume_carries_the_formats():
    from editz.agents.context import RunOptions
    from editz.cli_agents import _same, saved_flags
    opts = RunOptions(platforms=None, aspects=["9:16", "16:9"])
    assert RunOptions.from_json(opts.to_json()).aspects == ["9:16", "16:9"]
    flags = saved_flags({"options": opts.to_json(), "runner": "sdk", "budget_usd": None})
    assert flags["aspects"] == "9:16,16:9"
    assert _same("aspects", "9:16, 16:9", flags["aspects"]) and not _same("aspects", "16:9,9:16", flags["aspects"])
    old = {k: v for k, v in opts.to_json().items() if k != "aspects"}  # options saved before Plan 5
    assert saved_flags({"options": old})["aspects"] is None and RunOptions.from_json(old).aspects == []
```

- [ ] **Step 12: Regenerate the agent definition files and run everything**

Regenerate Plan 4's generated agent definitions (the prompts and the Cameraman's description changed), then run
the acceptance tests and the whole suite:

```bash
uv run editz agents export-defs          # .claude/agents/editz-*.md, .codex/agents/editz-*.toml
uv run pytest tests/test_agents_formats_mcp.py tests/test_agents_repo_files.py -q
uv run pytest -q
git add -A
git commit -m "feat: output formats through Plan 4's bindings and call files"
```

Expected: `3 passed` and `15 passed`, then the whole suite as reported in the header (`1092 passed, 21 skipped` on the checked
tree). `test_formats_rebuild_the_same_cameraman_over_mcp` runs one landscape-primary reel with a portrait extra
format through the in-process runner and through `editz mcp-serve` (Plan 4's loopback runner): the same camera
file, the same rejections, the call file's scope and the binding params carry the formats, and the reopened
`ServedCall` has the same aspects, outputs and `stitched_view` schema.

---

## Self-review

- **Spec coverage (issue #35):** 9:16 default (Tasks 1, 3, decisions 1–3); 16:9/4:5/1:1/4:3/custom W:H with
  validation and even, bounded sizes (Task 1); several formats from one edit (Tasks 3, 6, 8, 9, 11); config
  `[output] default_aspect` + sizes (Task 1); CLI `--aspect/--aspects` (Tasks 7, 10, 11); schema versioning (Task 3);
  FOV per format with clamp and warning, per-format overrides (Tasks 4, 5, 6); frame-accurate per-format reframe
  with per-format caches (Task 6); per-format captions and text sizes (Tasks 7, 8); export presets per (platform,
  format) with sources and validation (Tasks 1, 2, 9); safe zones per (platform, format) (Tasks 1, 2); agents per
  format, QA per format, checkpoints per format (Task 11); tests listed in the issue: golden frame counts/sizes
  (Task 6), zones/placement per format (Tasks 2, 8), export conformance (Task 9), libass in 16:9 and 4:5 (Tasks 7,
  8), back-compat (Task 3), CLI (Task 10), real sample (Task 12); docs (Task 12); Plan 4 coordination (Task 13).
- **Placeholder scan:** every code step is a complete file or an exact replace; every command has its expected
  result from the replay.
- **Type consistency:** `aspect` is always a normalised `"W:H"` string; `outputs()` / `select_outputs()` /
  `RunContext.outputs` keep the plan's order with its own format first; `load_reframed`/`load_draft`/`run_reframe`/
  `run_compose` take `aspect=None` meaning the plan's own; `Lens`, `Lost`, `Output` are defined where first used.

## Execution handoff

Plan complete and saved to `docs/superpowers/plans/2026-10-19-plan-5-output-formats.md`. Two execution options:

1. **Subagent-Driven (recommended)**: a fresh subagent per task, review between tasks (REQUIRED SUB-SKILL:
   superpowers:subagent-driven-development).
2. **Inline Execution**: execute the tasks in one session with checkpoints (REQUIRED SUB-SKILL:
   superpowers:executing-plans).

Either way: rebase onto Plan 4 first if it has merged (Task 13 lists what changes), and open the PR with
`Closes #35` in its description.
