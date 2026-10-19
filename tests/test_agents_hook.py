"""Issue #57: the Director's hook opens on the most dynamic moment, with motion in the first second."""
from pathlib import Path

from editz.agents.hook import HookSignals, hook_problems, ranked_openings
from editz.fsutil import write_json
from editz.project import Project, source_dir


def project_with_scores(tmp_path: Path, **sources) -> Project:
    project = Project(tmp_path, None)
    for sid, (gyro, scene, look) in sources.items():
        write_json(source_dir(tmp_path, "analysis", sid) / "scores.json",
                   {"gyro": gyro, "scene": scene, "look": look, "weights": {}, "content_type": "travel"})
    return project


def test_the_hook_must_open_on_a_top_moment_that_moves(tmp_path: Path):
    calm = [0.2] * 40
    gyro = [0.1] * 10 + [0.3] * 10 + [0.9, 0.95, 0.9, 0.8] + [0.3] * 16  # a still start, a hard turn at 20-24 s
    scene = [0.05] * 20 + [0.6, 0.7, 0.5, 0.3] + [0.05] * 16
    look = [0.75] * 40
    project = project_with_scores(tmp_path, A=(gyro, scene, look), B=(calm, [0.05] * 40, [0.7] * 40))
    sig = HookSignals(project)
    pool = [("A", 0.0, 8.0), ("A", 18.0, 26.0), ("B", 0.0, 8.0), ("B", 10.0, 18.0), ("A", 30.0, 38.0)]
    best = ranked_openings(sig, pool, 2.5)
    assert (best[0].source, best[0].start_s) == ("A", 20.0) and best[0].energy > 0.7
    problems = hook_problems(sig, pool, "A", 2.0, 4.4, 2.5)  # a static forward view
    assert len(problems) == 2 and "opening energy" in problems[0] and "A from 20s" in problems[0]
    assert "calmer than most" in problems[1]
    assert hook_problems(sig, pool, "A", 20.0, 22.4, 2.5) == []


def test_sources_without_scores_are_not_judged(tmp_path: Path):
    project = project_with_scores(tmp_path)
    assert hook_problems(HookSignals(project), [("X", 0.0, 4.0)], "X", 0.0, 2.0, 2.5) == []


def test_missing_gyro_reweights_the_other_signals(tmp_path: Path):
    project = Project(tmp_path, None)
    write_json(source_dir(tmp_path, "analysis", "C") / "scores.json", {"scene": [0.0, 1.0, 0.0], "look": [1.0] * 3})
    sig = HookSignals(project)
    o = sig.opening("C", 1.0, 1.0)
    assert o.energy == round(0.35 / 0.5 * 1.0 + 0.15 / 0.5 * 1.0, 4) and o.motion == 1.0
