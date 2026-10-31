"""CLI for the agents (Plans 3 and 4): `editz run`, `editz checkpoint`, `editz mcp-serve` and `editz agents
eval|check|pending|codex|export-defs`. Registered on editz.cli's app."""
import json
import re
from typing import Annotated

import typer

from editz.agents.checkpoints import TerminalConsole
from editz.agents.context import OptionsError, RunContext, RunOptions, parse_must, select_sources
from editz.agents.evals import run_evals
from editz.agents.interactive import (EXIT_AGENT, EXIT_CHECKPOINT, AwaitingAgent, AwaitingCheckpoint,
                                      InteractiveDecider, InteractiveRunner, inbox, read_pending, record_decision)
from editz.agents.orchestrator import ROLE_STAGE, STAGES, Pipeline, StageFailed, Stopped
from editz.agents.runner import AgentFailed
from editz.agents import select
from editz.agents.sdk import SdkRunner
from editz.agents.select import AGENTS, RUNNERS, RoutedRunner, make_runner, resolve
from editz.agents.usage import BudgetExceeded
from editz.cli import ProjectArg, _fail, _load_config, _project, app
from editz.aspects import parse_aspects
from editz.cli_reel import parse_captions, parse_formats
from editz.config import configured_prices, luts_root, music_root
from editz.library import LibraryError, load_entry
from editz.music import MusicError, resolve_track
from editz.project import ProjectError

agents_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(agents_app, name="agents", help="Agent tools: check, evals, interactive tasks.")
footage_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(footage_app, name="footage", help="The project's footage by capture time.")

ENGINES = None  # tests swap in stand-ins for the container and vision stages


def _font(text: str | None) -> tuple[str, str] | None:
    if not text:
        return None
    display, _, body = text.partition(",")
    return display.strip(), (body.strip() or display.strip())


def _options(cfg, project, from_stage, auto, length, reels, use, must, look, font, captions, music, platforms,
             platform, brief=None, since=None, until=None, invent=None, tier2=False) -> RunOptions:
    if from_stage is not None and from_stage not in STAGES and not re.match(ROLE_STAGE, from_stage):
        raise typer.BadParameter(f"--from must be one of: {', '.join(STAGES)}, or a role's x-<slug>")
    if invent is not None and invent not in ("off", "low", "normal", "bold"):
        raise typer.BadParameter("--invent must be off, low, normal or bold")
    if invent is not None and ("off", "low", "normal", "bold").index(invent) > (
            "off", "low", "normal", "bold").index(cfg.library.invent_max):
        raise typer.BadParameter("--invent exceeds [library] invent_max")
    try:
        musts = [parse_must(project, m) for m in must or []]
        chosen = select_sources(project, list(use or []), since, until)
        for m in musts:
            if m.source not in chosen:
                raise OptionsError(f"--must {m.label()} is not among the sources --use selects ({', '.join(chosen)})")
        if look:
            load_entry(luts_root(cfg), look)  # an unknown look would only fail after Scout and the Director ran
        if music:
            resolve_track(music_root(cfg), music)
    except (OptionsError, LibraryError, MusicError, ProjectError) as e:
        raise _fail(str(e)) from e
    return RunOptions(length_s=length or cfg.run.length_s, reels=reels or cfg.run.reels, auto=auto,
                      from_stage=from_stage, use=list(use or []), must=musts, look=look, font=_font(font),
                      captions=parse_captions(captions), music=music, platforms=platforms, platform=platform,
                      brief=brief, since=since, until=until, invent=invent or cfg.library.invent, tier2=bool(tier2))


OPTIONS_FILE = "options.json"  # runs/<ts>/options.json: what `editz run --resume` carries on with


def resume_command(project_name: str) -> list[str]:
    """What carries on where a run stopped: the saved options of the latest run (budget and runner included)."""
    return ["editz", "run", project_name, "--resume"]


def save_options(run_dir, opts: RunOptions, runner: str | None, budget_usd: float | None) -> None:
    from editz.fsutil import write_json

    write_json(run_dir / OPTIONS_FILE, {"options": opts.to_json(), "runner": runner, "budget_usd": budget_usd})


def latest_options(project) -> dict | None:
    for f in sorted((project.root / "runs").glob(f"*/{OPTIONS_FILE}"), reverse=True):
        try:
            return json.loads(f.read_text())
        except (OSError, ValueError):
            continue
    return None


def saved_flags(saved: dict) -> dict:
    """The saved run as the flags that would recreate it (None: the flag wasn't given)."""
    from editz.agents.context import MustSpec

    o = saved["options"]
    cap = o.get("captions")
    return {"length": o["length_s"], "reels": o["reels"], "use": o["use"] or None,
            "must": [MustSpec(**m).label() for m in o["must"]] or None, "look": o["look"],
            "font": ",".join(o["font"]) if o.get("font") else None,
            "captions": f"{cap['x']:g},{cap['y']:g}" if isinstance(cap, dict) else cap, "music": o["music"],
            "platforms": o["platforms"], "platform": o["platform"], "auto": True if o["auto"] else None,
            "aspects": ",".join(o.get("aspects") or []) or None,
            "brief": o.get("brief"), "since": o.get("since"), "until": o.get("until"),
            "invent": o.get("invent"), "tier2": True if o.get("tier2") else None,
            "runner": saved.get("runner"), "budget_usd": saved.get("budget_usd")}


def _same(key: str, a, b) -> bool:
    if key in ("length", "budget_usd"):
        return b is not None and float(a) == float(b)
    if key == "font":
        return b is not None and _font(a) == _font(b)
    if key == "aspects":  # "9:16, 16:9" and "9:16,16:9" are the same formats
        return b is not None and parse_aspects(a) == parse_aspects(b)
    return a == b


def resumed(project, given: dict, override: bool) -> dict:
    """--resume: the latest run's flags; a flag given again must match unless --override-options."""
    saved = latest_options(project)
    if saved is None:
        raise _fail("nothing to resume: no earlier `editz run` of this project saved its options", 2)
    flags = saved_flags(saved)
    for key, value in given.items():
        if value is not None and not _same(key, value, flags.get(key)) and not override:
            raise _fail(f"--resume: --{key.replace('_', '-')} {value} differs from the run being resumed "
                        f"({flags.get(key)}); drop it, or pass --override-options to change it", 2)
    return {k: (given[k] if given[k] is not None else flags.get(k)) for k in flags}


def read_brief(brief: str | None, brief_file: str | None) -> str | None:
    """--brief text or --brief-file <path> (UTF-8 Markdown), never both; blank means none."""
    from pathlib import Path

    if brief is not None and brief_file is not None:
        raise _fail("give --brief or --brief-file, not both", 2)
    if brief_file is not None:
        try:
            brief = Path(brief_file).expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise _fail(f"--brief-file {brief_file}: {e}", 2) from e
    return brief.strip() or None if brief is not None else None


def stdin_is_tty() -> bool:
    import sys

    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _prompt(question: str) -> str:
    return typer.prompt(question, default="", show_default=False)


_prompt.error = lambda msg: typer.echo(msg, err=True)  # type: ignore[attr-defined]
ASK = _prompt  # tests stand in for the terminal


def wants_intake(cfg, brief, auto: bool, resume: bool, runner: str | None) -> bool:
    """The start-of-run questionnaire: only for a person at a terminal starting a fresh, reviewed run."""
    if brief or auto or resume or not stdin_is_tty():
        return False
    return not any(select.wanted(cfg, a, runner) == "interactive" for a in AGENTS)  # an agent session drives it


def _factory(cfg, project, resume: list[str]):
    def make(name: str):
        if name == "sdk":
            return SdkRunner(prices=cfg.agents.prices)  # module-level name, so tests can stand in for it
        if name == "interactive":
            return InteractiveRunner(project.root, resume, role_runner=lambda: make_runner("claude-code", cfg, project.root),
                                     role_mode=cfg.roles.interactive)
        return make_runner(name, cfg, project.root)

    return make


@app.command("run")
def run_cmd(
    project_name: ProjectArg,
    from_stage: Annotated[str | None, typer.Option("--from", help=f"Redo from this stage: {', '.join(STAGES)}, "
                                                          "or a dynamic role's x-<slug>.")] = None,
    auto: Annotated[bool, typer.Option("--auto", help="Approve both checkpoints automatically.")] = False,
    length: Annotated[float | None, typer.Option("--length", min=5, help="Target reel length, seconds.")] = None,
    reels: Annotated[int | None, typer.Option("--reels", min=1, max=20, help="Number of reels.")] = None,
    use: Annotated[list[str] | None, typer.Option("--use", help="Only sources matching this glob (repeatable).")] = None,
    must: Annotated[list[str] | None, typer.Option("--must", help="<file>\\[@in-out] every reel must use (repeatable).")] = None,
    look: Annotated[str | None, typer.Option("--look", help="Apply this library look; skip proposals.")] = None,
    font: Annotated[str | None, typer.Option("--font", help='"<display>[,<body>]" font families.')] = None,
    captions: Annotated[str | None, typer.Option("--captions", help="auto|top|middle|bottom|x,y")] = None,
    music: Annotated[str | None, typer.Option("--music", help="Force this track (catalog id or file).")] = None,
    platforms: Annotated[str | None, typer.Option("--platforms", help="Comma list (default: all).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Optimise for one platform.")] = None,
    budget_usd: Annotated[float | None, typer.Option("--budget-usd", min=0.01, help="Agent spend cap.")] = None,
    runner: Annotated[str | None, typer.Option("--runner", help=f"Who runs the agents: {', '.join(RUNNERS)} "
                                               "(default: [agents] runner, auto).")] = None,
    resume: Annotated[bool, typer.Option("--resume", help="Carry on with the options of this project's latest "
                                         "run (budget and runner included).")] = False,
    override_options: Annotated[bool, typer.Option("--override-options", help="With --resume: let the flags "
                                                   "given now replace the saved ones.")] = False,
    aspects: Annotated[str | None, typer.Option("--aspects", help="Output formats, e.g. 9:16,16:9,4:5; the first is "
                                                "the one composed for (default: [output] default_aspect).")] = None,
    brief: Annotated[str | None, typer.Option("--brief", help="Creative direction for every agent: idea, story, "
                                              "mood, audience, must-haves.")] = None,
    brief_file: Annotated[str | None, typer.Option("--brief-file", help="Read the brief from this (Markdown) "
                                                   "file.")] = None,
    since: Annotated[str | None, typer.Option("--since", help="Only footage shot at or after this local date or "
                                              "datetime (2025-07-12, 2025-07-12T13:00).")] = None,
    until: Annotated[str | None, typer.Option("--until", help="Only footage shot at or before this; a date covers "
                                              "that whole day.")] = None,
    invent: Annotated[str | None, typer.Option("--invent", help="New asset budget: off, low, normal or bold.")] = None,
    tier2: Annotated[bool, typer.Option("--tier2", help="Allow sandboxed Python (Tier 2) assets this run: needs "
                                        "`editz build-image --fx`; counts double against --invent.")] = False,
) -> None:
    """Run the whole pipeline with the agents, from footage to per-platform exports."""
    cfg, project = _project(project_name)
    brief = read_brief(brief, brief_file)
    if resume:
        if from_stage is not None:
            raise _fail("--resume carries on where the run stopped; it can't be combined with --from", 2)
        given = {"length": length, "reels": reels, "use": use or None, "must": must or None, "look": look,
                 "font": font, "captions": captions, "music": music, "platforms": platforms, "platform": platform,
                 "auto": True if auto else None, "runner": runner, "budget_usd": budget_usd, "aspects": aspects,
                 "brief": brief, "since": since, "until": until, "invent": invent, "tier2": True if tier2 else None}
        r = resumed(project, given, override_options)
        length, reels, use, must, look, font, captions = (r["length"], r["reels"], r["use"], r["must"], r["look"],
                                                          r["font"], r["captions"])
        music, platforms, platform, auto = r["music"], r["platforms"], r["platform"], bool(r["auto"])
        runner, budget_usd, aspects = r["runner"], r["budget_usd"], r["aspects"]
        brief, since, until = r["brief"], r["since"], r["until"]
        invent, tier2 = r["invent"], bool(r.get("tier2"))
    elif wants_intake(cfg, brief, auto, from_stage is not None, runner):
        from editz.intake import questionnaire

        typer.echo("A few questions so the agents get it right the first time (Enter skips any of them).")
        given = {"use": use, "since": since, "until": until, "length": length, "reels": reels,
                 "platforms": platforms or platform, "aspects": aspects}
        i = questionnaire(ASK, platforms=list(cfg.platforms), length_default=cfg.run.length_s,
                          reels_default=cfg.run.reels, skip={k for k, v in given.items() if v})
        brief, use, since, until = (i.brief() or "").strip() or None, (use or i.use or None), (since or i.since), (until or i.until)
        length, reels, platforms, aspects = length or i.length, reels or i.reels, platforms or i.platforms, \
            aspects or i.aspects
        auto = auto or i.auto
    if budget_usd is not None:
        cfg = cfg.model_copy(update={"agents": cfg.agents.model_copy(update={"max_usd_per_run": budget_usd})})
    opts = _options(cfg, project, from_stage, auto, length, reels, use, must, look, font, captions, music,
                    platforms, platform, brief, since, until, invent, tier2)
    resume_cmd = resume_command(project.name)
    opts.aspects = parse_formats(aspects, None) or []  # Plan 5
    try:
        names = resolve(cfg, runner)
        routed = RoutedRunner(names, _factory(cfg, project, resume_cmd))
        for agent in AGENTS:  # fail now (missing extra, key or login), not after the first stages ran
            routed.runner_for(agent)
        ctx = RunContext.create(project, cfg, opts, routed)
    except (OptionsError, AgentFailed) as e:
        raise _fail(str(e)) from e
    save_options(ctx.run_dir, opts, runner, budget_usd)  # what `editz run --resume` carries on with
    if opts.brief:
        from editz.fsutil import write_text_atomic

        write_text_atomic(ctx.run_dir / "brief.md", opts.brief + "\n")
    if opts.since or opts.until:
        typer.echo(f"footage: {len(ctx.sources)} source(s) shot in the range: {', '.join(ctx.sources)}")
    if opts.tier2 or cfg.fx.enabled:
        from editz.tier2 import sandbox

        typer.echo(sandbox.tier2_status(cfg.fx.model_copy(update={"enabled": True})).line())
    interactive = "interactive" in names.values()
    decider = InteractiveDecider(project, cfg, resume_cmd) if interactive else None
    console = decider or TerminalConsole()
    shown = sorted(set(names.values()))
    console.say("runner: " + (shown[0] if len(shown) == 1 else ", ".join(f"{a} {n}" for a, n in names.items())))
    code = 0
    try:
        done = Pipeline(ctx, console, ENGINES, decider).run()
        console.say(f"done: reel(s) {', '.join(map(str, done))}")
    except AwaitingAgent as e:
        typer.echo(f"editz: {e}: the task is in {e.pending['dir']}")
        typer.echo(f"next: run the {e.pending['subagent']} subagent on it (see `editz agents pending {project.name}`), "
                   f"then: {' '.join(resume_cmd)}")
        code = EXIT_AGENT
    except AwaitingCheckpoint as e:
        typer.echo(f"editz: {e}: review {e.pending['page']} (summary: {inbox(project.root) / 'checkpoint.json'})")
        typer.echo(f"next: `editz checkpoint {project.name} --approve` (or --edit, --feedback \"...\""
                   + (", --look <name>" if e.pending["checkpoint"] == 2 else "") + f"), then: {' '.join(resume_cmd)}")
        code = EXIT_CHECKPOINT
    except Stopped as e:
        console.say(str(e))
    except StageFailed as e:
        typer.echo(f"editz: {e}", err=True)
        # finished stages are skipped from their status files, so the plain command resumes at the failed stage
        # (with the same options); `--from` would also redo every later stage of every reel
        typer.echo(f"resume with: editz run {project.name} --resume", err=True)
        code = 1
    except BudgetExceeded as e:
        typer.echo(f"editz: {e}", err=True)
        code = 1
    finally:
        u = ctx.ledger.data
        by = ", ".join(f"{k} ${v:.3f}" for k, v in sorted(u.by_agent.items())) or "none"
        typer.echo(f"agents: ${u.total_usd:.3f} of ${u.max_usd:.2f} ({by}); {u.total_tokens} tokens; "
                   f"usage: {ctx.ledger.path}")
    raise typer.Exit(code)


@agents_app.command("eval")
def eval_cmd(
    project_name: ProjectArg,
    runs: Annotated[int, typer.Option("--runs", min=1, max=20, help="Director runs.")] = 1,
    reels: Annotated[int, typer.Option("--reels", min=1, max=5)] = 1,
    length: Annotated[float | None, typer.Option("--length", min=5)] = None,
    budget_usd: Annotated[float, typer.Option("--budget-usd", min=0.01)] = 3.0,
    runner: Annotated[str | None, typer.Option("--runner", help="sdk, claude-code or codex (default: auto).")] = None,
    roles: Annotated[bool, typer.Option("--roles", help="Also run the seed roles on the Director's plans.")] = False,
) -> None:
    """Scout + Director evals on an analysed project (real model calls, capped by --budget-usd)."""
    cfg, project = _project(project_name)
    cfg = cfg.model_copy(update={"agents": cfg.agents.model_copy(update={"max_usd_per_run": budget_usd})})
    opts = RunOptions(length_s=length or cfg.run.length_s, reels=reels, auto=True)
    try:
        names = resolve(cfg, runner)
        if "interactive" in names.values():
            raise AgentFailed("evals need a headless runner (sdk, claude-code or codex)")
        ctx = RunContext.create(project, cfg, opts, RoutedRunner(names, _factory(cfg, project, [])))
        report = run_evals(ctx, runs, reels, roles=roles)
    except (OptionsError, AgentFailed, BudgetExceeded) as e:
        raise _fail(str(e)) from e
    s = report["summary"]
    typer.echo(f"director: {s['schema_ok']}/{s['director_runs']} valid, {s['first_try']} on the first try; "
               f"reels passing the evals: {s['reels_ok']}/{s['reels']}; ${s['usd']:.3f}")
    if "role_calls" in s:
        typer.echo(f"roles: {s['roles_accepted']}/{s['role_calls']} accepted, {s['roles_first_try']} on the first try")
    typer.echo(f"report: {ctx.run_dir / 'eval' / 'eval.json'}")


@agents_app.command("check")
def check_cmd() -> None:
    """Can the agents run? Which runner each agent gets, and what each runner needs. No model calls."""
    import os

    cfg, _ = _load_config()
    probe = select.SYSTEM_PROBE()
    rows = []
    try:
        import claude_agent_sdk
        from claude_agent_sdk._cli_version import __cli_version__
        rows.append(("sdk", True, f"claude-agent-sdk {claude_agent_sdk.__version__} (Claude Code CLI {__cli_version__})"))
    except ImportError:
        if "__compiled__" in globals():  # the standalone binary is built without the agents extra
            why = ("claude-agent-sdk is not part of the standalone binary; use `uv tool install \"editz[agents]\"` "
                   "(install.sh --extras agents) for the SDK runner")
        else:
            why = "claude-agent-sdk not installed: run `uv sync --extra agents`"
        rows.append(("sdk", False, why))
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    rows.append(("sdk", has_key, f"ANTHROPIC_API_KEY {'is set' if has_key else 'is not set'}"))
    auth = {}
    for name, check, key in (("claude-code", probe.claude, "claude"), ("codex", probe.codex, "codex")):
        ok, why = check()
        auth[name] = probe.auth(key) if ok else None
        if ok:
            why += f"; billing: {auth[name]}" + ("" if auth[name] == "subscription" else
                                                  " (not confirmed as a subscription: billed in dollars)")
        rows.append((name, ok, why))
    served = mcp_selftest()
    rows.append(("MCP server starts", served[0], served[1]))
    for name, ok, why in rows:
        typer.echo(f"[{'ok  ' if ok else 'no  '}] {name}: {why}")
    try:
        names = resolve(cfg, None, probe)
        ok = True
    except AgentFailed as e:
        names, ok = {}, False
        typer.echo(f"[FAIL] {e}")
    a = cfg.agents
    for name in AGENTS:
        x = getattr(a, name)
        model = (x.codex_model or "codex default") if names.get(name) == "codex" else x.model
        typer.echo(f"       {name}: {names.get(name, '?')} runner, {model} effort {x.effort}, {x.max_turns} turns, "
                   f"{x.max_images} images, ${x.max_usd:.2f} and {x.max_tokens} tokens per call")
        used = (x.codex_model or "codex-default") if names.get(name) == "codex" else x.model
        if names.get(name) in ("codex", "claude-code"):
            mode = auth.get(names[name])
            if mode == "subscription":
                priced = used in configured_prices(cfg)
                typer.echo(f"       {name}: subscription login, "
                           + (f"{used} is priced in [agents.prices]: dollars are estimated and enforced, with tokens"
                              if priced else f"{used} has no price in [agents.prices]: $0 billed per call; tokens, "
                              "turns and time are the hard limits"))
            else:
                typer.echo(f"       {name}: login is {mode or 'unknown'}, so calls are billed in dollars "
                           f"(the CLI's figure, else tokens x [agents.prices], else each call's ${x.max_usd:.2f} cap) "
                           "plus tokens, turns and time")
    typer.echo(f"       budget: ${a.max_usd_per_run:.2f} and {a.max_tokens_per_run} tokens per run; both are hard stops")
    typer.echo("       budget semantics per runner: sdk (API key) = dollars from the SDK's estimates (else tokens x "
               "[agents.prices], else the call's cap: never free) plus tokens; claude-code and codex ONLY when the "
               "login is confirmed as a subscription (claude.ai / ChatGPT; `billing:` above, detected each run) = "
               "$0 billed per call (cost_source subscription) unless you price the model in [agents.prices], then "
               "tokens x price (estimated) counts against the dollar budget too; with an API-key or unknown login "
               "they are billed in dollars like sdk (cost_source estimated or cap, never $0); tokens "
               "(max_tokens, max_tokens_per_run), turns and time always apply; interactive = not counted (the "
               "session's own limits apply)")
    if ok and "sdk" in names.values():
        ok = rows[0][1] and has_key
    if ok and any(n in ("claude-code", "codex", "interactive") for n in names.values()):
        ok = served[0]  # those runners need editz's own MCP server to start
    raise typer.Exit(0 if ok else 1)


def mcp_selftest() -> tuple[bool, str]:
    """Run `<editz> mcp-serve --selftest` as a subprocess (the same command the agent CLIs start)."""
    import subprocess

    from editz.selfexe import editz_argv

    try:
        p = subprocess.run([*editz_argv(), "mcp-serve", "--selftest"], capture_output=True, text=True, timeout=180)
        data = json.loads(p.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as e:
        return False, f"`editz mcp-serve --selftest` failed: {e}"
    if p.returncode == 0 and data.get("ok"):
        return True, f"`editz mcp-serve` answers MCP {data.get('protocolVersion')} for all five agents"
    return False, f"`editz mcp-serve --selftest`: {data.get('agent')}: {data.get('error')}"


@app.command("mcp-serve")
def mcp_serve_cmd(
    call: Annotated[str | None, typer.Option("--call", help="A call folder (the claude-code/codex runners).")] = None,
    interactive: Annotated[bool, typer.Option("--interactive", help="Serve the waiting interactive task.")] = False,
    agent: Annotated[str | None, typer.Option("--agent", help="With --interactive: the agent.")] = None,
    projects: Annotated[str | None, typer.Option("--projects", help="With --interactive: the projects folder "
                                                 "(default: from the config).")] = None,
    selftest: Annotated[bool, typer.Option("--selftest", help="Start each agent's server over stdio and check "
                                           "the handshake and tools; prints JSON, exits 0 or 1.")] = False,
) -> None:
    """A stdio MCP server with one agent's editz tools (started by Claude Code or Codex, not by hand)."""
    from editz.agents.mcpserve import main
    from editz.config import projects_root

    if selftest:
        main(["--selftest"])
    elif interactive:
        if projects is None:
            cfg, _ = _load_config()
            projects = str(projects_root(cfg))
        main(["--interactive", "--agent", agent or "", "--projects", projects])
    else:
        main(["--call", call] if call else [])


@agents_app.command("pending")
def pending_cmd(
    project_name: ProjectArg,
    as_json: Annotated[bool, typer.Option("--json", help="Print the waiting task or checkpoint as JSON.")] = False,
) -> None:
    """What an interactive run is waiting for: an agent task (exit 10) or a checkpoint (exit 11)."""
    _, project = _project(project_name)
    agent = read_pending(project.root)
    cp_file = inbox(project.root) / "checkpoint.json"
    checkpoint = json.loads(cp_file.read_text()) if cp_file.is_file() else None
    waiting = checkpoint or agent
    if as_json:
        typer.echo(json.dumps({"agent": agent, "checkpoint": checkpoint}, indent=1))
    elif waiting is None:
        typer.echo("nothing is waiting")
    elif checkpoint is not None:
        typer.echo(f"checkpoint {checkpoint['checkpoint']} (reels {checkpoint['reels']}): review {checkpoint['page']}")
        typer.echo(f"answer with `editz checkpoint {project.name}` " + " | ".join(checkpoint["answers"]))
    else:
        typer.echo(f"{agent['agent']} ({agent['stage']}" + (f", reel {agent['reel']}" if agent.get("reel") else "")
                   + f"): subagent {agent['subagent']}, MCP server {agent['mcp_server']}, task in {agent['dir']}")
    if waiting is not None and not as_json:
        typer.echo(f"then: {' '.join(waiting.get('resume') or ['editz', 'run', project.name])}")
    raise typer.Exit(0 if waiting is None else (EXIT_CHECKPOINT if checkpoint else EXIT_AGENT))


@app.command("checkpoint")
def checkpoint_cmd(
    project_name: ProjectArg,
    approve: Annotated[bool, typer.Option("--approve", help="Approve the plan (1) or the draft (2).")] = False,
    edit: Annotated[bool, typer.Option("--edit", help="Checkpoint 1: you edited reels/<n>/plan.json.")] = False,
    feedback: Annotated[str | None, typer.Option("--feedback", help="What should change (2: '<stage>: ...').")] = None,
    stage: Annotated[str | None, typer.Option("--stage", help="Checkpoint 2: the stage that redoes it.")] = None,
    look: Annotated[str | None, typer.Option("--look", help="Checkpoint 2: pick a look (name or number).")] = None,
    reject_asset: Annotated[str | None, typer.Option("--reject-asset", help="Reject an asset and re-plan without it.")] = None,
) -> None:
    """Answer the checkpoint an interactive `editz run` is waiting at; then re-run it."""
    _, project = _project(project_name)
    picked = [x for x in (approve, edit, feedback is not None, look is not None, reject_asset is not None) if x]
    if len(picked) != 1:
        raise _fail("give exactly one of --approve, --edit, --feedback, --look, --reject-asset", 2)
    action = ("reject-asset" if reject_asset is not None else
              "approve" if approve else "edited" if edit else "feedback" if feedback is not None else "look")
    try:
        d = record_decision(project.root, action, reject_asset or feedback or "", stage, look)
    except ValueError as e:
        raise _fail(str(e)) from e
    typer.echo(f"recorded: {action}" + (f" ({d.get('stage')})" if d.get("stage") else "")
               + (f"; now run: {' '.join(d['resume'])}" if d.get("resume") else ""))


@agents_app.command("codex", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def codex_cmd(ctx: typer.Context) -> None:
    """Start an interactive Codex session with the editz MCP servers (extra arguments go to codex)."""
    import os

    from editz.agents.external import find_cli

    exe = find_cli("codex")
    if exe is None:
        raise _fail("`codex` is not on PATH (or in the usual install folders)")
    os.execv(exe, codex_session_argv(exe) + list(ctx.args))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def codex_session_argv(exe: str, roles_dir=None, library: dict | None = None) -> list[str]:
    """codex with one editz_<agent> MCP server per agent (started like this install: binary or interpreter; tools
    pre-approved) and the editz-<agent> agent roles declared with `agents.<name>.config_file` pointing at role
    files written into the user cache (or roles_dir) from the packaged prompts."""
    from editz.agents.defs import codex_roles, library_roles, what
    from editz.agents.external import mcp_server_argv

    roles = codex_roles(roles_dir, library_roles(_load_config()[0]) if library is None else library)
    a = [exe]
    for agent in roles:  # the built-ins, then the library's offered dynamic roles (x-<slug>)
        key = f"mcp_servers.editz_{agent}"
        role = f"agents.editz-{agent}"
        server = mcp_server_argv("--interactive", "--agent", agent)
        a += ["-c", f'{key}.command={json.dumps(server[0])}',
              "-c", f'{key}.args={json.dumps(server[1:])}',
              "-c", f'{key}.default_tools_approval_mode="approve"',
              "-c", f'{role}.description={json.dumps(f"editz {agent}: {_one_line(what(agent))}", ensure_ascii=True)}',
              "-c", f'{role}.config_file={json.dumps(str(roles[agent]))}']
    return a


@agents_app.command("export-defs")
def export_defs_cmd(
    root: Annotated[str, typer.Option("--root", help="The workspace to write into (default: this folder).")] = ".",
    check: Annotated[bool, typer.Option("--check", help="Only report files that differ; exit 1 if any.")] = False,
    mcp_json: Annotated[str | None, typer.Option("--mcp-json", help="Also write an .mcp.json for THIS install "
                                                 "(e.g. the standalone binary) to this path.")] = None,
) -> None:
    """Write .claude/agents/editz-*.md, .codex/agents/editz-*.toml and .mcp.json into a workspace, generated from
    the packaged prompts."""
    from pathlib import Path

    from editz.agents.defs import agents, export, library_roles, merged_mcp_json, removals, stale
    from editz.fsutil import write_text_atomic

    roles = library_roles(_load_config()[0])  # the library's offered dynamic roles (x-<slug>)
    if check:
        bad = stale(Path(root), roles)
        for p in bad:
            typer.echo(f"stale: {p}")
        raise typer.Exit(1 if bad else 0)
    files = export(Path(root), roles)
    if mcp_json:  # one writer per file: --mcp-json is this install's config, merged into that file
        target = Path(mcp_json)
        files = {p: t for p, t in files.items() if p.resolve() != target.resolve()}
        files[target] = merged_mcp_json(target, None, agents(roles))
    for path, text in files.items():
        write_text_atomic(path, text)
        typer.echo(f"wrote {path}")
    for path in removals(Path(root), files):  # a role that is no longer offered (rejected or deleted)
        path.unlink()
        typer.echo(f"removed {path}")


def _fmt_duration(s: float | None) -> str:
    if s is None:
        return "?"
    m, sec = divmod(round(s), 60)
    return f"{m}:{sec:02d}"


@footage_app.command("list")
def footage_list_cmd(
    project_name: ProjectArg,
    since: Annotated[str | None, typer.Option("--since", "--from", help="Shot at or after this local date or "
                                              "datetime (2025-07-12, 2025-07-12T13:00).")] = None,
    until: Annotated[str | None, typer.Option("--until", "--to", help="Shot at or before this; a date covers "
                                              "that whole day.")] = None,
    use: Annotated[list[str] | None, typer.Option("--use", help="Only sources matching this glob (repeatable).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the list as JSON.")] = False,
) -> None:
    """The video sources with their capture time (and where it came from: filename, metadata or mtime), duration
    and resolution; --since/--until/--use show what `editz run` with the same flags would use."""
    from editz.footage import footage

    _, project = _project(project_name)
    try:
        chosen = set(select_sources(project, list(use or []), since, until))
    except OptionsError as e:
        raise _fail(str(e)) from e
    items = [f for f in footage(project) if f.id in chosen]
    items.sort(key=lambda f: (f.when is None, f.when or 0, f.id))
    if as_json:
        typer.echo(json.dumps({"project": project.name, "since": since, "until": until, "use": list(use or []),
                               "sources": [f.to_json() for f in items]}, indent=1))
        return
    for f in items:
        when = f.when.strftime("%Y-%m-%d %H:%M:%S") if f.when else "unknown            "
        res = f"{f.width}x{f.height}" if f.width and f.height else "?"
        typer.echo(f"{when}  {(f.origin or '-'):<8}  {_fmt_duration(f.duration_s):>6}  {res:>9}  {f.id}  "
                   f"({', '.join(f.files)})")
    total = sum(f.duration_s or 0 for f in items)
    typer.echo(f"{len(items)} source(s), {_fmt_duration(total)} in all")
