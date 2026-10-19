"""The start-of-run intake (#59): on an interactive terminal, `editz run` with no brief asks a short questionnaire
before anything runs. Every question is skippable with Enter (= the default, or "the agents decide"). Answers
become run flags (footage, length, reels, platforms, formats, auto-approve) and a structured Markdown brief for the
agents. Never asked with --auto, --resume, a --brief, a non-TTY stdin or the interactive runner."""
from collections.abc import Callable
from dataclasses import dataclass, field

from editz.aspects import parse_aspects
from editz.footage import FootageError, parse_when

Ask = Callable[[str], str]

# (key, brief section title, question) for the free-text answers that go into the brief, in order
TEXT = [
    ("idea", "Creative direction", "Creative direction: the idea and story arc"),
    ("mood", "Mood and audience", "Vibe/mood and target audience"),
    ("moments", "Moments", "Moments that must appear, or must not"),
    ("text", "Hook, captions and CTA", "Hook idea; captions on/off, tone, language, exact text; CTA"),
    ("music", "Music and audio", "Music (mood/genre, a track, or none); voice or ambient audio"),
    ("style", "Look and style", "Colour look, fonts/style, effects/transitions (none/subtle/bold)"),
]


@dataclass
class Intake:
    answers: dict[str, str] = field(default_factory=dict)  # TEXT key -> answer (answered ones only)
    footage: str | None = None  # the user's own words about the footage, kept in the brief
    use: list[str] = field(default_factory=list)
    since: str | None = None
    until: str | None = None
    length: float | None = None
    reels: int | None = None
    platforms: str | None = None
    aspects: str | None = None
    auto: bool = False

    def brief(self) -> str | None:
        """The answers as a Markdown brief (None when every text question was skipped)."""
        parts = [f"## {title}\n\n{self.answers[key]}" for key, title, _ in TEXT if self.answers.get(key)]
        if self.footage:
            parts.insert(min(2, len(parts)), f"## Footage\n\n{self.footage}")
        return ("# Brief\n\n" + "\n\n".join(parts) + "\n") if parts else None


def _ask(ask: Ask, question: str, parse=None, tries: int = 3):
    """One question; Enter skips (None). A parse error re-asks, up to `tries` times, then skips."""
    for _ in range(tries):
        text = (ask(question) or "").strip()
        if not text:
            return None
        if parse is None:
            return text
        try:
            return parse(text)
        except (ValueError, FootageError) as e:
            ask_error = getattr(ask, "error", None)
            (ask_error or (lambda m: None))(f"  {e}; try again or press Enter to skip")
    return None


def _date(text: str) -> str:
    parse_when(text)
    return text


def _length(text: str) -> float:
    v = float(text.rstrip("s"))
    if v < 5:
        raise ValueError("the length must be at least 5 seconds")
    return v


def _reels(text: str) -> int:
    v = int(text)
    if not 1 <= v <= 20:
        raise ValueError("between 1 and 20 reels")
    return v


def _platforms(known: list[str]) -> Callable[[str], str]:
    def parse(text: str) -> str:
        names = [n.strip() for n in text.split(",") if n.strip()]
        bad = [n for n in names if n not in known]
        if bad:
            raise ValueError(f"unknown platform(s) {', '.join(bad)} (known: {', '.join(known)})")
        return ",".join(names)

    return parse


def _aspects(text: str) -> str:
    parse_aspects(text)
    return text


def _yes(text: str) -> bool:
    if text.lower() in ("y", "yes"):
        return True
    if text.lower() in ("n", "no"):
        return False
    raise ValueError("answer y or n")


def questionnaire(ask: Ask, *, platforms: list[str], length_default: float, reels_default: int,
                  skip: set[str] = frozenset()) -> Intake:
    """Ask everything not already given on the command line (`skip`: use, since, until, length, reels,
    platforms, aspects). Questions name their default; Enter takes it."""
    i = Intake()
    for key, _, question in TEXT[:2]:
        if (a := _ask(ask, f"{question} (Enter to skip)")):
            i.answers[key] = a
    if "use" not in skip:
        i.footage = _ask(ask, "Which footage, in your words (Enter to skip)")
        globs = _ask(ask, "Footage files: globs, comma-separated (Enter = all)")
        i.use = [g.strip() for g in (globs or "").split(",") if g.strip()]
    if "since" not in skip:
        i.since = _ask(ask, "Footage shot from, YYYY-MM-DD[THH:MM] local time (Enter = any)", _date)
    if "until" not in skip:
        i.until = _ask(ask, "Footage shot until, YYYY-MM-DD[THH:MM]; a date covers the whole day (Enter = any)",
                       _date)
    for key, _, question in TEXT[2:3]:
        if (a := _ask(ask, f"{question} (Enter to skip)")):
            i.answers[key] = a
    if "length" not in skip:
        i.length = _ask(ask, f"Reel length in seconds (Enter = {length_default:g})", _length)
    if "reels" not in skip:
        i.reels = _ask(ask, f"Number of reels (Enter = {reels_default})", _reels)
    if "platforms" not in skip:
        i.platforms = _ask(ask, f"Platforms, comma-separated: {', '.join(platforms)} (Enter = all)",
                           _platforms(platforms))
    if "aspects" not in skip:
        i.aspects = _ask(ask, "Output formats, e.g. 9:16,16:9,4:5 (Enter = the default)", _aspects)
    for key, _, question in TEXT[3:]:
        if (a := _ask(ask, f"{question} (Enter: the agents decide)")):
            i.answers[key] = a
    i.auto = bool(_ask(ask, "Approve both checkpoints automatically? y/N (Enter = no, review them)", _yes))
    return i
