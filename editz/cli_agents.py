"""CLI for the agents (Plan 3): `editz run`, `editz mcp-serve` and `editz agents eval`. Registered on
editz.cli's app."""
from typing import Annotated

import typer

from editz.agents.checkpoints import TerminalConsole
from editz.agents.context import OptionsError, RunContext, RunOptions, parse_must, select_sources
from editz.agents.evals import run_evals
from editz.agents.orchestrator import STAGES, Pipeline, StageFailed, Stopped
from editz.agents.runner import AgentFailed
from editz.agents.sdk import SdkRunner
from editz.agents.usage import BudgetExceeded
from editz.cli import ProjectArg, _fail, _load_config, _project, app
from editz.cli_reel import parse_captions
from editz.config import luts_root, music_root
from editz.library import LibraryError, load_entry
from editz.music import MusicError, resolve_track
from editz.project import ProjectError

agents_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(agents_app, name="agents", help="Agent tools: evals.")

ENGINES = None  # tests swap in stand-ins for the container and vision stages


def _font(text: str | None) -> tuple[str, str] | None:
    if not text:
        return None
    display, _, body = text.partition(",")
    return display.strip(), (body.strip() or display.strip())


def _options(cfg, project, from_stage, auto, length, reels, use, must, look, font, captions, music, platforms,
             platform) -> RunOptions:
    if from_stage is not None and from_stage not in STAGES:
        raise typer.BadParameter(f"--from must be one of: {', '.join(STAGES)}")
    try:
        musts = [parse_must(project, m) for m in must or []]
        chosen = select_sources(project, list(use or []))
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
                      captions=parse_captions(captions), music=music, platforms=platforms, platform=platform)


@app.command("run")
def run_cmd(
    project_name: ProjectArg,
    from_stage: Annotated[str | None, typer.Option("--from", help=f"Redo from this stage: {', '.join(STAGES)}.")] = None,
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
) -> None:
    """Run the whole pipeline with the agents, from footage to per-platform exports."""
    cfg, project = _project(project_name)
    if budget_usd is not None:
        cfg = cfg.model_copy(update={"agents": cfg.agents.model_copy(update={"max_usd_per_run": budget_usd})})
    opts = _options(cfg, project, from_stage, auto, length, reels, use, must, look, font, captions, music,
                    platforms, platform)
    try:
        ctx = RunContext.create(project, cfg, opts, SdkRunner(prices=cfg.agents.prices))
    except (OptionsError, AgentFailed) as e:
        raise _fail(str(e)) from e
    console = TerminalConsole()
    code = 0
    try:
        done = Pipeline(ctx, console, ENGINES).run()
        console.say(f"done: reel(s) {', '.join(map(str, done))}")
    except Stopped as e:
        console.say(str(e))
    except StageFailed as e:
        typer.echo(f"editz: {e}", err=True)
        # finished stages are skipped from their status files, so the plain command resumes at the failed stage
        # (with the same options); `--from` would also redo every later stage of every reel
        typer.echo(f"resume with: editz run {project.name}", err=True)
        code = 1
    except BudgetExceeded as e:
        typer.echo(f"editz: {e}", err=True)
        code = 1
    finally:
        u = ctx.ledger.data
        by = ", ".join(f"{k} ${v:.3f}" for k, v in sorted(u.by_agent.items())) or "none"
        typer.echo(f"agents: ${u.total_usd:.3f} of ${u.max_usd:.2f} ({by}); usage: {ctx.ledger.path}")
    raise typer.Exit(code)


@agents_app.command("eval")
def eval_cmd(
    project_name: ProjectArg,
    runs: Annotated[int, typer.Option("--runs", min=1, max=20, help="Director runs.")] = 1,
    reels: Annotated[int, typer.Option("--reels", min=1, max=5)] = 1,
    length: Annotated[float | None, typer.Option("--length", min=5)] = None,
    budget_usd: Annotated[float, typer.Option("--budget-usd", min=0.01)] = 3.0,
) -> None:
    """Scout + Director evals on an analysed project (real API calls, capped by --budget-usd)."""
    cfg, project = _project(project_name)
    cfg = cfg.model_copy(update={"agents": cfg.agents.model_copy(update={"max_usd_per_run": budget_usd})})
    opts = RunOptions(length_s=length or cfg.run.length_s, reels=reels, auto=True)
    try:
        ctx = RunContext.create(project, cfg, opts, SdkRunner(prices=cfg.agents.prices))
        report = run_evals(ctx, runs, reels)
    except (OptionsError, AgentFailed, BudgetExceeded) as e:
        raise _fail(str(e)) from e
    s = report["summary"]
    typer.echo(f"director: {s['schema_ok']}/{s['director_runs']} valid, {s['first_try']} on the first try; "
               f"reels passing the evals: {s['reels_ok']}/{s['reels']}; ${s['usd']:.3f}")
    typer.echo(f"report: {ctx.run_dir / 'eval' / 'eval.json'}")


@agents_app.command("check")
def check_cmd() -> None:
    """Is everything the agents need here? (SDK, API key in the environment, configured models.) No API calls."""
    import os

    cfg, _ = _load_config()
    ok = True
    try:
        import claude_agent_sdk
        from claude_agent_sdk._cli_version import __cli_version__
        typer.echo(f"[ok  ] claude-agent-sdk {claude_agent_sdk.__version__} (Claude Code CLI {__cli_version__})")
    except ImportError:
        ok = False
        if "__compiled__" in globals():  # the standalone binary is built without the agents extra
            typer.echo("[FAIL] claude-agent-sdk is not part of the standalone binary; "
                       "use `uv tool install \"editz[agents]\"` (install.sh --extras agents) for the SDK runner")
        else:
            typer.echo("[FAIL] claude-agent-sdk not installed: run `uv sync --extra agents`")
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    ok &= has_key
    typer.echo(f"[{'ok  ' if has_key else 'FAIL'}] ANTHROPIC_API_KEY {'is set' if has_key else 'is not set'}")
    a = cfg.agents
    for name in ("scout", "director", "colorist", "cameraman", "qa"):
        x = getattr(a, name)
        typer.echo(f"       {name}: {x.model} effort {x.effort}, {x.max_turns} turns, {x.max_images} images, "
                   f"${x.max_usd:.2f}/call")
    typer.echo(f"       budget: ${a.max_usd_per_run:.2f} per run")
    raise typer.Exit(0 if ok else 1)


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
