"""What every stage of one `editz run` shares: the project, config, options, runner, ledger and run folder."""
import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from editz.agents.binding import Binding, Bound, bind
from editz.agents.cuts import SourceInfo
from editz.agents.prompting import system_prompt, with_brief
from editz.agents.runner import AgentRequest, AgentRunner, Block, ImageBudget, ToolSpec, run_agent
from editz.agents.tools import ToolContext
from editz.agents.usage import Ledger
from editz.config import AgentConfig, Config
from editz.edit import Point
from editz.platforms import PlatformError, select_outputs, shortest_cap
from editz.probe import load_probe
from editz.project import Project, ProjectError

_MUST_RE = re.compile(r"^(?P<file>[^@]+?)(?:@(?P<a>\d+(?:\.\d+)?)-(?P<b>\d+(?:\.\d+)?))?$")


class OptionsError(Exception):
    pass


@dataclass(frozen=True)
class MustSpec:
    """--must <file>[@in-out]: a source (by id or file name) or a range of it every reel must use."""

    source: str
    in_s: float | None = None
    out_s: float | None = None

    def label(self) -> str:
        return self.source + (f"@{self.in_s:g}-{self.out_s:g}" if self.in_s is not None else "")


def parse_must(project: Project, text: str) -> MustSpec:
    m = _MUST_RE.match(text.strip())
    if not m:
        raise OptionsError(f"--must takes <file>[@in-out], e.g. VID_x.insv@12-18 (got {text!r})")
    name = m.group("file")
    for s in project.manifest.sources:
        if name == s.id or name in s.files or Path(name).name in s.files:
            a, b = m.group("a"), m.group("b")
            if a is not None and float(b) <= float(a):
                raise OptionsError(f"--must {text}: out must be after in")
            return MustSpec(s.id, float(a) if a else None, float(b) if b else None)
    raise OptionsError(f"--must {text}: no source {name!r} in project {project.name}")


def select_sources(project: Project, globs: list[str], since: str | None = None, until: str | None = None,
                   probe=None) -> list[str]:
    """--use: sources whose id or any file name matches one of the globs (default: all); --since/--until: only
    those whose capture time (editz.footage) is in that range. Both given: both must match."""
    from editz.footage import FootageError, TimeRange, ffprobe_json, footage, in_range

    ids = [s.id for s in project.manifest.sources if s.kind == "video"]
    keep = ids if not globs else [s.id for s in project.manifest.sources if s.kind == "video" and any(
        fnmatch.fnmatch(s.id, g) or any(fnmatch.fnmatch(f, g) for f in s.files) for g in globs)]
    if globs and not keep:
        raise OptionsError(f"--use {' '.join(globs)} matches no video source in {project.name}")
    try:
        window = TimeRange.parse(since, until)
    except FootageError as e:
        raise OptionsError(f"--since/--until: {e}") from e
    if not window.active:
        return keep
    dated = in_range([f for f in footage(project, details=False, probe=probe or ffprobe_json) if f.id in keep],
                     window)
    if not dated:
        what = f"--use {' '.join(globs)} and " if globs else ""
        raise OptionsError(f"{what}--since/--until ({window.describe()}) match no video source in {project.name}; "
                           f"see `editz footage list {project.name}` for capture times")
    chosen = {f.id for f in dated}
    return [i for i in keep if i in chosen]


@dataclass
class RunOptions:
    length_s: float = 30.0
    reels: int = 1
    auto: bool = False
    from_stage: str | None = None
    use: list[str] = field(default_factory=list)
    must: list[MustSpec] = field(default_factory=list)
    look: str | None = None
    font: tuple[str, str] | None = None
    captions: Literal["auto", "top", "middle", "bottom"] | Point | None = None
    music: str | None = None
    platforms: str | None = None
    platform: str | None = None
    aspects: list[str] = field(default_factory=list)  # output formats, first = the one composed for (Plan 5)
    brief: str | None = None  # --brief / --brief-file: the user's creative direction for every agent (#59)
    since: str | None = None  # --since / --until: footage capture-time range, as typed (#59)
    until: str | None = None
    invent: str | None = None
    tier2: bool = False  # --tier2: sandboxed Python assets for this run (spec §11; [fx] enabled for the run)

    def to_json(self) -> dict:
        """Plain JSON (call files, run.json); from_json() reads it back."""
        return {"length_s": self.length_s, "reels": self.reels, "auto": self.auto, "from_stage": self.from_stage,
                "use": list(self.use), "must": [{"source": m.source, "in_s": m.in_s, "out_s": m.out_s}
                                                for m in self.must],
                "look": self.look, "font": list(self.font) if self.font else None,
                "captions": self.captions.model_dump() if isinstance(self.captions, Point) else self.captions,
                "music": self.music, "platforms": self.platforms, "platform": self.platform,
                "aspects": list(self.aspects), "brief": self.brief, "since": self.since, "until": self.until,
                "invent": self.invent, **({"tier2": True} if self.tier2 else {})}

    @classmethod
    def from_json(cls, data: dict) -> "RunOptions":
        d = dict(data)
        d["must"] = [MustSpec(**m) for m in d.get("must") or []]
        d["font"] = tuple(d["font"]) if d.get("font") else None
        if isinstance(d.get("captions"), dict):
            d["captions"] = Point.model_validate(d["captions"])
        return cls(**d)


@dataclass
class RunContext:
    project: Project
    cfg: Config
    opts: RunOptions
    runner: AgentRunner
    ledger: Ledger
    run_dir: Path
    sources: list[str] = field(default_factory=list)  # after --use
    platforms: list[str] = field(default_factory=list)  # every selected platform, in order
    aspects: list[str] = field(default_factory=list)  # --aspects, else [output] default_aspect
    outputs: dict[str, list[str]] = field(default_factory=dict)  # format -> its platforms
    role_agents: dict[str, AgentConfig] = field(default_factory=dict)  # dynamic roles of this run (x-<slug>)
    _calls: int = 0
    _tool_sets: int = 0

    @classmethod
    def create(cls, project: Project, cfg: Config, opts: RunOptions, runner: AgentRunner,
               now: datetime | None = None) -> "RunContext":
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")
        run_dir = project.root / "runs" / stamp
        run_dir.mkdir(parents=True)
        if opts.tier2 and not cfg.fx.enabled:  # --tier2: [fx] enabled for every stage of this run
            cfg = cfg.model_copy(update={"fx": cfg.fx.model_copy(update={"enabled": True})})
        ledger = Ledger(run_dir / "usage.json", cfg.agents.max_usd_per_run, cfg.agents.max_tokens_per_run)
        ctx = cls(project, cfg, opts, runner, ledger, run_dir)
        try:
            ctx.aspects = list(opts.aspects) or [cfg.output.default_aspect]
            ctx.outputs = select_outputs(cfg, ctx.aspects, opts.platforms, opts.platform)
            ctx.platforms = list(dict.fromkeys(n for names in ctx.outputs.values() for n in names))
            ctx.sources = select_sources(project, opts.use, opts.since, opts.until)
        except (PlatformError, ProjectError) as e:
            raise OptionsError(str(e)) from e
        return ctx

    @property
    def cap_s(self) -> float:
        """The shortest duration cap among the selected (format, platform) pairs."""
        return shortest_cap(self.cfg, self.outputs) if self.outputs else min(
            self.cfg.platforms[n].max_duration_s for n in self.platforms)

    @property
    def authoring_scope_id(self) -> str:
        """One invention allowance across reels, restarts and stage redoes."""
        options = self.opts.to_json()
        for key in ("from_stage", "auto", "look", "captions", "font", "aspects", "platforms", "platform"):
            options.pop(key, None)
        value = {"project": self.project.name, "sources": sorted(self.sources), "options": options}
        return "run-" + hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:32]

    @property
    def authoring_invention(self) -> str:
        levels = ("off", "low", "normal", "bold")
        level = self.opts.invent or self.cfg.library.invent
        brief = (self.opts.brief or "").lower()
        if not self.opts.auto and level != "off" and re.search(r"\b(new|signature|experimental)\b", brief):
            level = levels[min(levels.index(level) + 1, levels.index(self.cfg.library.invent_max))]
        if re.search(r"\b(consisten(?:t|cy)|reuse|earlier reels)\b", brief):
            level = levels[min(levels.index(level), 1)]
        return levels[min(levels.index(level), levels.index(self.cfg.library.invent_max))]

    def source_info(self) -> dict[str, SourceInfo]:
        probe = load_probe(self.project)
        return {sid: SourceInfo(p.fps, p.frame_count) for sid, p in probe.sources.items() if p.ok and p.fps > 0}

    @classmethod
    def reopen(cls, project: Project, cfg: Config, opts: RunOptions, run_dir: Path, sources: list[str],
               platforms: list[str], aspects: list[str] | None = None,
               outputs: dict[str, list[str]] | None = None, role_agents: dict | None = None) -> "RunContext":
        """The run a call file belongs to, in another process (`editz mcp-serve`): no runner, no ledger. A call
        file written before Plan 5 has no aspects/outputs: 9:16 with the run's platforms."""
        aspects = list(aspects or [cfg.output.default_aspect])
        outputs = {a: list(n) for a, n in (outputs or {aspects[0]: list(platforms)}).items()}
        roles = {k: AgentConfig.model_validate(v) for k, v in (role_agents or {}).items()}
        return cls(project, cfg, opts, None, None, run_dir, list(sources), list(platforms), aspects, outputs, roles)

    def scope(self) -> dict:
        """What reopen() needs, as JSON: written into every call file (editz/agents/callfile.py)."""
        return {"project": str(self.project.root), "run_dir": str(self.run_dir),
                "config": self.cfg.model_dump(mode="json"), "options": self.opts.to_json(),
                "sources": list(self.sources), "platforms": list(self.platforms),
                "aspects": list(self.aspects), "outputs": {a: list(n) for a, n in self.outputs.items()},
                **({"role_agents": {k: v.model_dump(mode="json") for k, v in self.role_agents.items()}}
                   if self.role_agents else {})}

    def tool_context(self, out_dir: Path, budget: ImageBudget) -> ToolContext:
        """Tools see the run's own format and its platforms (Plan 5); the same in-process and in mcp-serve."""
        main = self.aspects[0] if self.aspects else self.cfg.output.default_aspect
        return ToolContext(self.project, self.cfg, out_dir, budget, list(self.outputs.get(main, self.platforms)),
                           main)

    def agent(self, name: str) -> AgentConfig:
        if name.startswith("x-"):  # a dynamic role: its manifest's model and budget (editz/agents/roles.py)
            if name not in self.role_agents:
                raise KeyError(f"dynamic role {name} is not part of this run")
            return self.role_agents[name]
        return getattr(self.cfg.agents, name)

    def tools(self, budget: ImageBudget) -> ToolContext:
        self._tool_sets += 1  # one folder per tool set: file counters restart per set, so nothing is overwritten
        return self.tool_context(self.run_dir / "tools" / f"{self._tool_sets:03d}", budget)

    def request(self, agent: str, prompt: str, stage: str, reel: int | None, content: list[Block], output,
                submit_help: str, tools: list[ToolSpec] | None = None, check=None,
                budget: ImageBudget | None = None, system: str | None = None) -> AgentRequest:
        """`prompt` names a packaged prompt; a dynamic role passes its assembled `system` instead."""
        a = self.agent(agent)
        if self.opts.brief:
            content = with_brief(content, self.opts.brief)
        return AgentRequest(agent=agent, stage=stage, reel=reel, model=a.model, effort=a.effort,
                            max_turns=a.max_turns, max_usd=a.max_usd, max_images=a.max_images,
                            timeout_s=a.timeout_s or self.cfg.agents.timeout_s,
                            system=system if system is not None else system_prompt(prompt), content=content,
                            output=output, submit_help=submit_help, tools=tools or [], check=check,
                            budget=budget or ImageBudget(0), max_tokens=a.max_tokens)

    def bound(self, agent: str, prompt: str, stage: str, reel: int | None, content: list[Block], binding: Binding,
              submit_help: str, system: str | None = None) -> tuple[AgentRequest, Bound]:
        """A request whose tools and checks come from its Binding (editz/agents/binding.py), so any runner can
        rebuild them. Returns the Bound too: some stages read its state after the answer is accepted."""
        budget = ImageBudget(0)
        b = bind(self, self.tools(budget), binding)
        req = self.request(agent, prompt, stage, reel, content, b.output, submit_help, tools=b.tools, check=b.check,
                           budget=budget, system=system)
        req.binding, req.scope = binding, self.scope()
        req.max_submissions = b.submissions
        from editz.agents.library_tools import bind_provenance
        bind_provenance(self, b, req)
        return req, b

    def call(self, req: AgentRequest):
        self._calls += 1
        workdir = self.run_dir / "calls" / f"{self._calls:03d}-{req.agent}"
        workdir.mkdir(parents=True, exist_ok=True)
        return run_agent(req, self.runner, self.ledger, workdir)

    def rel(self, path: Path) -> str:
        return str(path.relative_to(self.project.root))
