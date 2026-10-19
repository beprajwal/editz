"""How a call's prompt and its tool results look on the wire (Anthropic/MCP content blocks). One rendering for
every runner: the sdk runner's in-process tools, `editz mcp-serve` and the claude-code runner's user message."""
import base64
from pathlib import Path

from editz.agents.prompting import untrusted
from editz.agents.runner import Block, ImageBlock, ToolResult


def b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def user_blocks(content: list[Block]) -> list[dict]:
    """The user message: text blocks, and each image as a labelled base64 image block."""
    blocks: list[dict] = []
    for b in content:
        if isinstance(b, ImageBlock):
            blocks.append({"type": "text", "text": f"Image: {b.label}"})
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": b.media_type,
                                                      "data": b64(b.path)}})
        else:
            blocks.append({"type": "text", "text": b})
    return blocks


def tool_blocks(result: ToolResult) -> list[dict]:
    """A tool result as MCP content. The text always goes back inside an escaped
    <untrusted_data name="tool_result"> block (tool output can carry footage- or metadata-derived text, and
    submit_result rejections quote what the agent wrote); images follow, each with its label."""
    content: list[dict] = [{"type": "text", "text": untrusted(
        "tool_result", result.text or ("error" if result.is_error else "ok"))}]
    for img in result.images:
        content.append({"type": "text", "text": f"Image: {img.label}"})
        content.append({"type": "image", "data": b64(img.path), "mimeType": img.media_type})
    return content
