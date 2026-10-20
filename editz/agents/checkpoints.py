"""The two human checkpoints in the terminal (or approved automatically with --auto)."""
import sys
from dataclasses import dataclass
from typing import Literal, Protocol

import typer

from editz.agents.schemas import REDO_ORDER


class Console(Protocol):
    def ask(self, prompt: str) -> str: ...
    def say(self, text: str) -> None: ...


class TerminalConsole:
    def ask(self, prompt: str) -> str:
        if not sys.stdin.isatty():
            raise CheckpointUnavailable("a checkpoint needs an interactive terminal; re-run with --auto to approve "
                                        "automatically")
        return typer.prompt(prompt, default="", show_default=False).strip()

    def say(self, text: str) -> None:
        typer.echo(text)


class ScriptedConsole:
    """Tests: answers in order; everything said is kept."""

    def __init__(self, answers: list[str]):
        self.answers = list(answers)
        self.said: list[str] = []

    def ask(self, prompt: str) -> str:
        self.said.append(f"? {prompt}")
        if not self.answers:
            raise AssertionError(f"no scripted answer for: {prompt}")
        return self.answers.pop(0)

    def say(self, text: str) -> None:
        self.said.append(text)


class CheckpointUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Decision:
    action: Literal["approve", "edited", "feedback", "look", "quit", "reject-asset"]
    text: str = ""
    stage: str | None = None
    look: int | None = None


def split_stage(text: str) -> tuple[str | None, str]:
    """'cameraman: keep the rider in frame' -> ('cameraman', 'keep the rider in frame')."""
    head, sep, rest = text.partition(":")
    key = head.strip().lower().replace(" ", "-")
    if sep and key in REDO_ORDER:
        return key, rest.strip()
    return None, text.strip()


def checkpoint1(console: Console, page: str) -> Decision:
    console.say(f"Checkpoint 1: review the plan in {page}")
    while True:
        a = console.ask("[a]pprove, [e]dited plan.json, [f]eedback for the Director, [q]uit").lower()
        if a in ("a", "approve"):
            return Decision("approve")
        if a in ("e", "edited"):
            return Decision("edited")
        if a in ("q", "quit"):
            return Decision("quit")
        if a in ("f", "feedback"):
            text = console.ask("What should the Director change?")
            if text:
                return Decision("feedback", text, "director")


def checkpoint2(console: Console, page: str, looks: int) -> Decision:
    console.say(f"Checkpoint 2: review the draft in {page}")
    picks = "/".join(str(k) for k in range(1, looks + 1))
    while True:
        a = console.ask(f"[a]pprove, pick look [{picks}], [f]eedback naming a stage, [q]uit").lower()
        if a in ("a", "approve"):
            return Decision("approve")
        if a in ("q", "quit"):
            return Decision("quit")
        if a.isdigit() and 1 <= int(a) <= looks:
            return Decision("look", look=int(a) - 1)
        if a in ("f", "feedback"):
            text = console.ask(f"What should change? Start with the stage ({', '.join(REDO_ORDER)}:)")
            stage, rest = split_stage(text)
            while stage is None:
                stage = console.ask(f"Which stage should redo it? ({', '.join(REDO_ORDER)})").strip().lower()
                stage = stage if stage in REDO_ORDER else None
            if rest:
                return Decision("feedback", rest, stage)


class Decider(Protocol):
    def checkpoint1(self, page, reels: list[int]) -> Decision: ...
    def checkpoint2(self, page, reel: int, looks: list) -> Decision: ...


class ConsoleDecider:
    """The terminal checkpoints above (the default); the interactive runner has its own (interactive.py)."""

    def __init__(self, console: Console):
        self.console = console

    def checkpoint1(self, page, reels: list[int]) -> Decision:
        return checkpoint1(self.console, str(page))

    def checkpoint2(self, page, reel: int, looks: list) -> Decision:
        return checkpoint2(self.console, str(page), len(looks))
