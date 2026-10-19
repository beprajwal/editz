"""<call dir>/call.json: one agent session as data, for runners whose tools run in another process.

The claude-code and codex runners write it next to the session's MCP config; the interactive runner writes it
under the project's interactive/ folder. `editz mcp-serve` reads it back and rebuilds exactly the tools and
checks the orchestrator would use in-process: the Binding (editz/agents/binding.py) names them, the scope
reopens the run (project, the run's whole config, options, sources, platforms). Prompt images are referenced
by path, never copied.
"""
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from editz.agents.runner import AgentCall, Block, ImageBlock
from editz.fsutil import write_json

CALL_FILE = "call.json"


class CallFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    key: str
    agent: str
    stage: str
    reel: int | None = None
    session: int = 1
    model: str
    effort: str
    max_turns: int
    max_images: int
    prompt_images: int
    timeout_s: int
    system: str
    content: list[dict]  # {"text": ...} or {"image": <absolute path>, "label": ...}, in order
    tools: list[str]  # every tool the session may call, submit_result last
    submit_help: str
    binding: dict
    scope: dict

    def blocks(self) -> list[Block]:
        return [ImageBlock(Path(b["image"]), b["label"]) if "image" in b else b["text"] for b in self.content]


def call_file(call: AgentCall) -> CallFile:
    if call.binding is None or call.scope is None:
        raise ValueError(f"{call.agent}: this call has no binding, so its tools can't run in another process")
    content = [{"image": str(Path(b.path).resolve()), "label": b.label} if isinstance(b, ImageBlock)
               else {"text": b} for b in call.content]
    return CallFile(key=call.key, agent=call.agent, stage=call.stage, reel=call.reel, session=call.session,
                    model=call.model, effort=call.effort, max_turns=call.max_turns, max_images=call.max_images,
                    prompt_images=call.images, timeout_s=call.timeout_s, system=call.system, content=content,
                    tools=call.tool_names(), submit_help=call.submit_help, binding=call.binding.to_json(),
                    scope=call.scope)


def write_call(call: AgentCall, workdir: Path) -> CallFile:
    cf = call_file(call)
    write_json(workdir / CALL_FILE, cf.model_dump(mode="json"))
    return cf


def read_call(workdir: Path) -> CallFile:
    return CallFile.model_validate(json.loads((workdir / CALL_FILE).read_text()))
