"""What every stage of one `editz run` shares: the project, config, options, runner, ledger and run folder."""
import fnmatch
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from editz.agents.cuts import SourceInfo
from editz.agents.prompting import system_prompt
from editz.agents.runner import AgentRequest, AgentRunner, Block, ImageBudget, ToolSpec, run_agent
from editz.agents.tools import ToolContext
from editz.agents.usage import Ledger
from editz.config import AgentConfig, Config
from editz.edit import Point
from editz.platforms import PlatformError, select_platforms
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


def select_sources(project: Project, globs: list[str]) -> list[str]:
    """--use: sources whose id or any file name matches one of the globs (default: all)."""
    ids = [s.id for s in project.manifest.sources if s.kind == "video"]
    if not globs:
        return ids
    keep = [s.id for s in project.manifest.sources if s.kind == "video" and any(
        fnmatch.fnmatch(s.id, g) or any(fnmatch.fnmatch(f, g) for f in s.files) for g in globs)]
    if not keep:
        raise OptionsError(f"--use {' '.join(globs)} matches no video source in {project.name}")
    return keep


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


@dataclass
class RunContext:
    project: Project
    cfg: Config
    opts: RunOptions
    runner: AgentRunner
    ledger: Ledger
    run_dir: Path
    sources: list[str] = field(default_factory=list)  # after --use
    platforms: list[str] = field(default_factory=list)
    _calls: int = 0
    _tool_sets: int = 0

    @classmethod
    def create(cls, project: Project, cfg: Config, opts: RunOptions, runner: AgentRunner,
               now: datetime | None = None) -> "RunContext":
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")
        run_dir = project.root / "runs" / stamp
        run_dir.mkdir(parents=True)
        ledger = Ledger(run_dir / "usage.json", cfg.agents.max_usd_per_run, cfg.agents.max_tokens_per_run)
        ctx = cls(project, cfg, opts, runner, ledger, run_dir)
        try:
            ctx.platforms = select_platforms(cfg, opts.platforms, opts.platform)
            ctx.sources = select_sources(project, opts.use)
        except (PlatformError, ProjectError) as e:
            raise OptionsError(str(e)) from e
        return ctx

    @property
    def cap_s(self) -> float:
        """The shortest duration cap among the selected platforms."""
        return min(self.cfg.platforms[n].max_duration_s for n in self.platforms)

    def source_info(self) -> dict[str, SourceInfo]:
        probe = load_probe(self.project)
        return {sid: SourceInfo(p.fps, p.frame_count) for sid, p in probe.sources.items() if p.ok and p.fps > 0}

    def agent(self, name: str) -> AgentConfig:
        return getattr(self.cfg.agents, name)

    def tools(self, budget: ImageBudget) -> ToolContext:
        self._tool_sets += 1  # one folder per tool set: file counters restart per set, so nothing is overwritten
        return ToolContext(self.project, self.cfg, self.run_dir / "tools" / f"{self._tool_sets:03d}", budget,
                           list(self.platforms))

    def request(self, agent: str, prompt: str, stage: str, reel: int | None, content: list[Block], output,
                submit_help: str, tools: list[ToolSpec] | None = None, check=None,
                budget: ImageBudget | None = None) -> AgentRequest:
        a = self.agent(agent)
        return AgentRequest(agent=agent, stage=stage, reel=reel, model=a.model, effort=a.effort,
                            max_turns=a.max_turns, max_usd=a.max_usd, max_images=a.max_images,
                            timeout_s=self.cfg.agents.timeout_s, system=system_prompt(prompt), content=content,
                            output=output, submit_help=submit_help, tools=tools or [], check=check,
                            budget=budget or ImageBudget(0))

    def call(self, req: AgentRequest):
        self._calls += 1
        workdir = self.run_dir / "calls" / f"{self._calls:03d}-{req.agent}"
        workdir.mkdir(parents=True, exist_ok=True)
        return run_agent(req, self.runner, self.ledger, workdir)

    def rel(self, path: Path) -> str:
        return str(path.relative_to(self.project.root))
