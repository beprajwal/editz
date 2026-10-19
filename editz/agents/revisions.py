"""<project>/revisions.json: what a stage still has to redo, kept until it has been redone.

A send-back (QA, compose, checkpoint feedback) changes a stage's request: the feedback is part of what the agent
is asked. If the run stops before that stage finishes (interactive mode exits 10 to let a session do the work;
a crash; Ctrl-C), the next `editz run` must rebuild exactly the same request, or the agent's accepted revision
is ignored (a request without the feedback has another key) and the user's feedback is lost. So the feedback is
written here before anything acts on it (and before a checkpoint answer is consumed), and removed only when the
stage has completed. The send-back counts live here too, so redo_limit holds across those restarts; a reel's
counts are reset when its draft is approved at checkpoint 2.

Keys: "director" ({"reels": [...]}) and "<reel>:<stage>".
"""
import json
from pathlib import Path

from editz.agents.prompting import Untrusted
from editz.fsutil import write_json


class Revisions:
    def __init__(self, project_root: Path):
        self.path = project_root / "revisions.json"
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("feedback", {})
        self.data.setdefault("redos", {})

    def _save(self) -> None:
        if self.data["feedback"] or any(self.data["redos"].values()):
            write_json(self.path, self.data)
        elif self.path.exists():
            self.path.unlink()

    def remember(self, key: str, text: str, **extra) -> None:
        self.data["feedback"][key] = {"text": str(text), "untrusted": getattr(text, "name", None), **extra}
        self._save()

    def get(self, key: str) -> dict | None:
        return self.data["feedback"].get(key)

    def text(self, key: str) -> str | None:
        rec = self.get(key)
        if rec is None:
            return None
        return Untrusted(rec["text"], rec["untrusted"]) if rec.get("untrusted") else rec["text"]

    def done(self, key: str) -> None:
        if self.data["feedback"].pop(key, None) is not None:
            self._save()

    def redos(self) -> dict[int, dict[str, int]]:
        return {int(r): dict(c) for r, c in self.data["redos"].items()}

    def save_redos(self, redos: dict[int, dict[str, int]]) -> None:
        self.data["redos"] = {str(r): c for r, c in redos.items() if c}
        self._save()
