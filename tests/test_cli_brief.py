"""#59: `editz run --brief/--brief-file/--since/--until`, the start-of-run questionnaire and `editz footage list`."""
import json
from pathlib import Path

import pytest
from agentfix import agents, copy_template, fake_engines, template, write_config
from media import SID, needs_ffmpeg
from typer.testing import CliRunner

import editz.cli_agents as cli_agents
from editz.agents.prompting import user_brief
from editz.cli import app

pytestmark = needs_ffmpeg
cli = CliRunner()
BRIEF = "Chill golden-hour ride; English captions; end on the lake."
RUN = ["--length", "6", "--platforms", "reels"]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


@pytest.fixture
def trip(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path))
    return project, cfg


def _saved(project) -> dict:
    return json.loads(sorted((project.root / "runs").glob("*/options.json"))[-1].read_text())


def test_the_brief_reaches_every_agent(trip, monkeypatch):
    project, cfg = trip
    fake = agents(project, cfg)
    monkeypatch.setattr(cli_agents, "SdkRunner", lambda **kw: fake)
    r = cli.invoke(app, ["run", "trip", "--auto", *RUN, "--brief", BRIEF])
    assert r.exit_code == 0, r.output
    seen = {c.agent for c in fake.calls}
    assert seen == {"scout", "director", "colorist", "cameraman", "qa"}
    for c in fake.calls:  # right after the <task> block, escaped, in every call
        assert c.content[0].startswith("<task>") and c.content[1] == user_brief(BRIEF), c.agent
        assert "<user_brief>" in c.system
    assert _saved(project)["options"]["brief"] == BRIEF
    assert (sorted((project.root / "runs").glob("*/brief.md"))[-1]).read_text() == BRIEF + "\n"


def test_brief_file_and_resume_keep_the_brief(trip, tmp_path: Path):
    project, _ = trip
    md = tmp_path / "brief.md"
    md.write_text("# Brief\n\nSunset only.\n")
    r = cli.invoke(app, ["run", "trip", "--runner", "interactive", *RUN, "--brief-file", str(md)])
    assert r.exit_code == 10, r.output
    assert _saved(project)["options"]["brief"] == "# Brief\n\nSunset only."
    r = cli.invoke(app, ["run", "trip", "--resume"])
    assert r.exit_code == 10 and _saved(project)["options"]["brief"] == "# Brief\n\nSunset only."
    r = cli.invoke(app, ["run", "trip", "--resume", "--brief", "something else"])
    assert r.exit_code == 2 and "--brief something else differs" in r.output
    r = cli.invoke(app, ["run", "trip", "--resume", "--brief", "something else", "--override-options"])
    assert r.exit_code == 10 and _saved(project)["options"]["brief"] == "something else"


def test_brief_and_brief_file_are_exclusive(trip, tmp_path: Path):
    md = tmp_path / "b.md"
    md.write_text("x")
    r = cli.invoke(app, ["run", "trip", "--brief", "a", "--brief-file", str(md)])
    assert r.exit_code == 2 and "not both" in r.output
    r = cli.invoke(app, ["run", "trip", "--brief-file", str(tmp_path / "missing.md")])
    assert r.exit_code == 2 and "--brief-file" in r.output


def test_since_until_select_by_capture_time_and_are_saved(trip):
    project, _ = trip  # SID was shot 2026-10-12 10:15:00 (from its file name)
    r = cli.invoke(app, ["run", "trip", "--runner", "interactive", *RUN, "--since", "2026-10-12",
                         "--until", "2026-10-12"])
    assert r.exit_code == 10 and f"footage: 1 source(s) shot in the range: {SID}" in r.output, r.output
    o = _saved(project)["options"]
    assert (o["since"], o["until"]) == ("2026-10-12", "2026-10-12")
    r = cli.invoke(app, ["run", "trip", "--resume"])
    assert r.exit_code == 10 and _saved(project)["options"]["until"] == "2026-10-12"


def test_a_range_that_matches_nothing_is_a_clear_error(trip):
    r = cli.invoke(app, ["run", "trip", *RUN, "--until", "2026-10-12T10:14"])
    assert r.exit_code == 1 and "match no video source in trip" in r.output and "editz footage list" in r.output
    r = cli.invoke(app, ["run", "trip", *RUN, "--use", f"{SID}*", "--since", "2026-10-13"])
    assert r.exit_code == 1 and f"--use {SID}* and --since/--until" in r.output
    r = cli.invoke(app, ["run", "trip", *RUN, "--since", "last tuesday"])
    assert r.exit_code == 1 and "not an ISO date" in r.output


def test_footage_list_shows_capture_time_origin_duration_and_resolution(trip):
    r = cli.invoke(app, ["footage", "list", "trip"])
    assert r.exit_code == 0, r.output
    line = r.output.splitlines()[0]
    assert line.startswith("2026-10-12 10:15:00  filename") and SID in line and "0:12" in line
    assert "1 source(s)" in r.output
    r = cli.invoke(app, ["footage", "list", "trip", "--json", "--from", "2026-10-12T10:00", "--to", "2026-10-12"])
    data = json.loads(r.output)
    s = data["sources"][0]
    assert (s["id"], s["captured"], s["origin"], s["duration_s"]) == (SID, "2026-10-12T10:15:00", "filename", 12.0)
    assert s["width"] and s["height"] and data["since"] == "2026-10-12T10:00"
    r = cli.invoke(app, ["footage", "list", "trip", "--since", "2027-01-01"])
    assert r.exit_code == 1 and "match no video source" in r.output


# ---- the start-of-run questionnaire -----------------------------------------------------------------------


class Terminal:
    """Scripted answers by question prefix; unknown questions are skipped (Enter)."""

    def __init__(self, answers: dict[str, list[str]]):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.asked: list[str] = []

    def __call__(self, question: str) -> str:
        self.asked.append(question)
        for prefix, queue in self.answers.items():
            if question.startswith(prefix) and queue:
                return queue.pop(0)
        return ""

    def error(self, msg: str) -> None:
        self.asked.append("ERROR " + msg)


def _tty(monkeypatch, term, tty=True):
    monkeypatch.setattr(cli_agents, "stdin_is_tty", lambda: tty)
    monkeypatch.setattr(cli_agents, "ASK", term)


def test_questionnaire_answers_become_saved_options_and_a_brief(trip, monkeypatch):
    project, cfg = trip
    fake = agents(project, cfg)
    monkeypatch.setattr(cli_agents, "SdkRunner", lambda **kw: fake)
    term = Terminal({"Creative direction": ["Two friends chase the sunset"],
                     "Vibe": ["chill, for riders"],
                     "Which footage": ["the lake loop"],
                     "Footage shot from": ["yesterday", "2026-10-12"],  # a bad date is asked again
                     "Reel length": ["6"],
                     "Number of reels": ["1"],
                     "Music": ["lo-fi, no voice"],
                     "Approve both": ["y"]})
    _tty(monkeypatch, term)
    r = cli.invoke(app, ["run", "trip", "--platforms", "reels"])
    assert r.exit_code == 0, r.output
    assert any(q.startswith("ERROR ") and "not an ISO date" in q for q in term.asked)
    assert not any(q.startswith("Platforms") for q in term.asked)  # given on the command line
    o = _saved(project)["options"]
    assert (o["length_s"], o["reels"], o["auto"], o["since"], o["until"]) == (6.0, 1, True, "2026-10-12", None)
    assert o["brief"].startswith("# Brief\n\n## Creative direction\n\nTwo friends chase the sunset")
    assert "## Mood and audience\n\nchill, for riders" in o["brief"] and "## Footage\n\nthe lake loop" in o["brief"]
    assert "## Music and audio\n\nlo-fi, no voice" in o["brief"] and "Look and style" not in o["brief"]
    assert all(user_brief(o["brief"]) in c.content for c in fake.calls)


def test_skipping_every_question_keeps_the_defaults(trip, monkeypatch):
    project, cfg = trip
    monkeypatch.setattr(cli_agents, "SdkRunner", lambda **kw: agents(project, cfg))
    term = Terminal({})
    _tty(monkeypatch, term)
    r = cli.invoke(app, ["run", "trip"])  # the fake agents' 6 s plan may not fit the default length: no matter
    assert len(term.asked) > 10 and not any(q.startswith("ERROR") for q in term.asked) and "Traceback" not in r.output
    o = _saved(project)["options"]  # saved before any stage runs
    assert (o["brief"], o["use"], o["since"], o["until"], o["auto"]) == (None, [], None, None, False)
    assert (o["length_s"], o["reels"], o["aspects"], o["platforms"]) == (cfg.run.length_s, cfg.run.reels, [], None)


@pytest.mark.parametrize("args,tty", [(["--auto"], True), (["--brief", "x"], True), ([], False),
                                      (["--runner", "interactive"], True)])
def test_no_questions_with_auto_a_brief_no_tty_or_the_interactive_runner(trip, monkeypatch, args, tty):
    def never(q):
        raise AssertionError(f"asked {q!r}")

    _tty(monkeypatch, never, tty)
    monkeypatch.setattr(cli_agents, "SdkRunner", lambda **kw: (_ for _ in ()).throw(cli_agents.AgentFailed("stop")))
    r = cli.invoke(app, ["run", "trip", *RUN, *args])
    assert "asked" not in r.output and r.exit_code in (1, 10), r.output


def test_no_questions_on_resume(trip, monkeypatch):
    cli.invoke(app, ["run", "trip", "--runner", "interactive", *RUN])

    def never(q):
        raise AssertionError(f"asked {q!r}")

    _tty(monkeypatch, never)
    r = cli.invoke(app, ["run", "trip", "--resume"])
    assert r.exit_code == 10, r.output
