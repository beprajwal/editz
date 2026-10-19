"""Prompt assembly. Instructions come from editz/agents/prompts/*.md; every piece of data that came from
footage, files, music/font metadata, other agents or the user goes inside a delimited block, JSON-encoded with
<, > and & escaped, so no data can close the block or pose as an instruction."""
import json
from importlib import resources

from editz.agents.runner import Block, ImageBlock

COMMON = "_common"


def load_prompt(name: str) -> str:
    return (resources.files("editz.agents") / "prompts" / f"{name}.md").read_text(encoding="utf-8")


def system_prompt(agent: str) -> str:
    """The shared rules, then the agent's own prompt. Static text only, so it caches across calls."""
    return load_prompt(COMMON).strip() + "\n\n" + load_prompt(agent).strip() + "\n"


def encode(data) -> str:
    text = json.dumps(data, ensure_ascii=True, indent=1, sort_keys=True, default=str)
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def untrusted(name: str, data) -> str:
    """Data, never instructions. `name` is ours (a constant), the payload is escaped JSON."""
    if not name.replace("_", "").isalnum():
        raise ValueError(f"bad block name {name!r}")
    return f'<untrusted_data name="{name}">\n{encode(data)}\n</untrusted_data>'


def user_feedback(text: str) -> str:
    """The person running editz: trusted intent, still escaped so it can't break the framing."""
    return f"<user_feedback>\n{encode(text)}\n</user_feedback>"


def user_brief(text: str) -> str:
    """The creative direction the person running editz gave for the whole run (--brief): trusted intent, escaped
    like user_feedback so it can't break the framing."""
    return f"<user_brief>\n{encode(text)}\n</user_brief>"


def with_brief(content: list, brief: str | None) -> list:
    """The call's content with the run's brief right after its <task> block (every agent gets it)."""
    if not brief or not brief.strip():
        return list(content)
    at = 1 if content and isinstance(content[0], str) and content[0].startswith("<task>") else 0
    return [*content[:at], user_brief(brief.strip()), *content[at:]]


class Untrusted(str):
    """Feedback text that is data, not the user's own words (QA issues written by an agent, compose errors that
    quote plan text). The prompt helpers put it in an escaped <untrusted_data> block instead of <user_feedback>."""

    name: str

    def __new__(cls, text: str, name: str) -> "Untrusted":
        obj = super().__new__(cls, text)
        obj.name = name
        return obj


def feedback_block(feedback: str) -> str:
    return untrusted(feedback.name, str(feedback)) if isinstance(feedback, Untrusted) else user_feedback(feedback)


def task(text: str) -> str:
    return f"<task>\n{text.strip()}\n</task>"


def image(path, label: str) -> ImageBlock:
    return ImageBlock(path, label)


def render(system: str, content: list[Block], tools: list[str]) -> str:
    """A stable text rendering of a call for snapshot tests (images become placeholders)."""
    parts = ["=== system ===", system.rstrip(), "=== tools ===", ", ".join(tools), "=== user ==="]
    for b in content:
        parts.append(f"[image: {b.label}]" if isinstance(b, ImageBlock) else b.rstrip())
    return "\n".join(parts) + "\n"
