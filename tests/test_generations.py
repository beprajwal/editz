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
    assert generations.current(base) == g2 and not g1.exists()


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
