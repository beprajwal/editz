from pathlib import Path

import pytest

import editz.generations as generations


def test_commit_repoints_and_collects(tmp_path: Path):
    base = tmp_path / "out"
    assert generations.current(base) is None
    g1 = generations.new(base)
    (g1 / "a.txt").write_text("one")
    generations.commit(base, g1)
    assert generations.current(base) == g1
    g2 = generations.new(base)
    assert g2.name == "gen-2" and generations.current(base) == g1  # not live until committed
    generations.commit(base, g2)
    assert generations.current(base) == g2 and g1.exists()  # the previous generation stays for late readers
    g3 = generations.new(base)
    generations.commit(base, g3)
    assert generations.current(base) == g3 and g2.exists() and not g1.exists()
    assert not (g3 / ".building").exists()


def test_failed_commit_keeps_the_old_generation(tmp_path: Path, monkeypatch):
    base = tmp_path / "out"
    g1 = generations.new(base)
    generations.commit(base, g1)
    g2 = generations.new(base)

    def boom(path, data):
        raise OSError("injected manifest failure")

    monkeypatch.setattr(generations, "write_json", boom)
    with pytest.raises(OSError, match="injected"):
        generations.commit(base, g2)
    assert generations.current(base) == g1 and g1.is_dir()


@pytest.mark.parametrize("manifest", ['{"generation": "../../etc"}', '{"generation": "gen-9"}', "not json"])
def test_bad_or_dangling_manifest_reads_as_nothing(tmp_path: Path, manifest: str):
    base = tmp_path / "out"
    generations.commit(base, generations.new(base))
    (base / "current.json").write_text(manifest)
    assert generations.current(base) is None


def test_interrupt_during_cleanup_keeps_the_new_live_generation(tmp_path: Path, monkeypatch):
    """Reviewer regression B3d: Ctrl-C while old generations are deleted must not discard the new live one."""
    base = tmp_path / "out"
    old = generations.new(base)
    generations.commit(base, old)
    generations.commit(base, generations.new(base))  # `old` is now two generations behind
    new = generations.new(base)
    (new / "data.json").write_text("{}")
    real = generations.shutil.rmtree

    def interrupt(path, *args, **kwargs):
        if Path(path) == old:
            raise KeyboardInterrupt("injected Ctrl-C during cleanup")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(generations.shutil, "rmtree", interrupt)
    with pytest.raises(KeyboardInterrupt):
        try:
            generations.commit(base, new)
        except BaseException:
            generations.discard(new)  # what every writer's error path does
            raise
    monkeypatch.undo()
    assert generations.current(base) == new and (new / "data.json").is_file()
    generations.collect(base)  # the leftover old generation goes on the next cleanup
    assert not old.exists()


def test_concurrent_writer_is_not_collected(tmp_path: Path):
    """Review B: B is still building gen-2 when A commits gen-3; A's collect must not delete gen-2."""
    base = tmp_path / "out"
    generations.commit(base, generations.new(base))  # gen-1 live
    b = generations.new(base)  # gen-2, still building
    (b / "partial.txt").write_text("half")
    a = generations.new(base)  # gen-3
    generations.commit(base, a)
    generations.collect(base)
    assert b.is_dir() and (b / "partial.txt").is_file()
    assert generations.current(base) == a
    generations.commit(base, b)  # B finishes later and goes live
    assert generations.current(base) == b and (b / "partial.txt").is_file()


def test_crashed_writer_folder_is_collectable(tmp_path: Path):
    base = tmp_path / "out"
    generations.commit(base, generations.new(base))
    dead = generations.new(base)
    generations._release(dead)  # as if its process died: the lock is gone
    (dead / generations.BUILDING).write_text("")
    generations.commit(base, generations.new(base))
    generations.commit(base, generations.new(base))
    assert not dead.exists()


def test_collect_sweeps_stray_manifest_temp_files(tmp_path: Path):
    import os
    base = tmp_path / "out"
    generations.commit(base, generations.new(base))
    stale = base / ".current.json.abc123.tmp"
    stale.write_text("{}")
    os.utime(stale, (1, 1))
    fresh = base / ".current.json.fresh.tmp"
    fresh.write_text("{}")
    generations.collect(base)
    assert not stale.exists() and fresh.exists()


def test_previous_pointer_is_what_collect_keeps(tmp_path: Path):
    """gen-1 live with a reader on it, gen-2 still building, gen-3 commits: gen-1 (the recorded previous) survives."""
    import json
    base = tmp_path / "out"
    g1 = generations.new(base)
    generations.commit(base, g1)
    g2 = generations.new(base)  # in progress
    g3 = generations.new(base)
    generations.commit(base, g3)
    assert json.loads((base / "current.json").read_text()) == {"generation": "gen-3", "previous": "gen-1"}
    assert g1.is_dir() and g2.is_dir() and g3.is_dir()
    generations.commit(base, g2)  # B finishes: previous becomes gen-3; gen-1 is no longer referenced
    assert json.loads((base / "current.json").read_text())["previous"] == "gen-3"
    assert not g1.exists() and g3.is_dir()
