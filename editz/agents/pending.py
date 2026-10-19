"""Where interactive tasks wait, readable without the rest of interactive mode (the MCP server needs it):
<project>/interactive/pending.json names the one agent task a project waits on; a task_token names exactly that
task (project, call key, session, and a nonce written with it), so tool calls can be bound to the task get_task
showed and fail closed when it changed."""
import json
from pathlib import Path


def inbox(project_root: Path) -> Path:
    return project_root / "interactive"


def read_pending(project_root: Path) -> dict | None:
    p = inbox(project_root) / "pending.json"
    return json.loads(p.read_text()) if p.is_file() else None


def find_pending(projects: Path, agent: str) -> list[dict]:
    """Every agent task waiting for `agent` in the projects under `projects` (at most one per project)."""
    hits = []
    for p in sorted(projects.glob("*/interactive/pending.json")):
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if data.get("agent") == agent:
            hits.append(data)
    return hits


def task_token(pending: dict) -> str:
    """Names one waiting task exactly: project, call key, session and the nonce written with it."""
    return f"{pending['project']}:{pending['key']}:{pending['session']}:{pending['nonce']}"


def pending_for_token(projects: Path, agent: str, token: str) -> dict | None:
    """The waiting task the token names, if it is still exactly that task (else None: fail closed)."""
    parts = token.split(":")
    if len(parts) != 4 or not parts[0] or "/" in parts[0] or parts[0].startswith("."):
        return None
    p = projects / parts[0] / "interactive" / "pending.json"
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return data if data.get("agent") == agent and task_token(data) == token else None
