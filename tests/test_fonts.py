import json
import os
from pathlib import Path

import pytest
from fontfix import make_font

from editz.fonts import (
    FontError, add_font, find_family, font_info, font_path, instantiate, load_catalog, pick_file, sha256_bytes,
)


def test_font_info(tmp_path: Path):
    info = font_info(make_font(tmp_path / "b.ttf", family="Test Sans", style="Bold", weight=700).read_bytes())
    assert (info["family"], info["legacy_family"], info["weight"], info["bold"], info["variable"]) == (
        "Test Sans", "Test Sans", 700, True, False)
    with pytest.raises(FontError, match="not a TrueType"):
        font_info(b"definitely not a font" * 10)
    with pytest.raises(FontError, match="WOFF"):
        font_info(b"wOF2" + bytes(100))


def test_instantiate_static_naming_and_determinism(tmp_path: Path):
    var = make_font(tmp_path / "v.ttf", family="Test Sans", variable=True).read_bytes()
    bold = instantiate(var, "Test Sans", 700)
    assert bold == instantiate(var, "Test Sans", 700)  # deterministic bytes
    info = font_info(bold)
    assert (info["legacy_family"], info["subfamily"], info["weight"], info["bold"], info["variable"]) == (
        "Test Sans", "Bold", 700, True, False)
    black = font_info(instantiate(var, "Test Sans", 900))
    assert (black["legacy_family"], black["family"], black["subfamily"], black["bold"]) == (
        "Test Sans Black", "Test Sans", "Regular", False)
    with pytest.raises(FontError, match="outside"):
        instantiate(var, "Test Sans", 950)
    with pytest.raises(FontError, match="not a variable"):
        instantiate(make_font(tmp_path / "s.ttf").read_bytes(), "x", 400)


def test_add_user_font(tmp_path: Path):
    root = tmp_path / "fonts"
    mine = make_font(tmp_path / "My Brand Font.ttf", family="My Brand", style="Bold", weight=700)
    fam = add_font(root, mine, ["bold", "energetic"], ["display"])
    assert (fam.id, fam.license, fam.source, fam.tags, fam.roles) == (
        "my-brand", "user-supplied", "user", ["bold", "energetic"], ["display"])
    assert fam.files[0].path == "user/my-brand/My_Brand_Font.ttf" and fam.files[0].ass_bold
    assert sha256_bytes((root / fam.files[0].path).read_bytes()) == fam.files[0].sha256
    regular = make_font(root / "dropped.ttf", family="My Brand")  # already inside fonts/: recorded in place
    fam = add_font(root, regular, ["calm"], ["body"])
    assert [f.path for f in fam.files] == ["dropped.ttf", "user/my-brand/My_Brand_Font.ttf"]
    assert fam.tags == ["bold", "calm", "energetic"] and fam.roles == ["body", "display"]
    assert [f.id for f in load_catalog(root).families] == ["my-brand"]


def test_add_font_rejections(tmp_path: Path):
    root = tmp_path / "fonts"
    (tmp_path / "x.woff").write_bytes(b"wOFF")
    with pytest.raises(FontError, match="only .ttf and .otf"):
        add_font(root, tmp_path / "x.woff", [], [])
    (tmp_path / "fake.ttf").write_text("hello")
    with pytest.raises(FontError, match="not a TrueType"):
        add_font(root, tmp_path / "fake.ttf", [], [])
    with pytest.raises(FontError, match="variable"):
        add_font(root, make_font(tmp_path / "v.ttf", variable=True), [], [])
    with pytest.raises(FontError, match="--tags/--role: 'spooky'"):
        add_font(root, make_font(tmp_path / "o.ttf", family="Other"), ["spooky"], [])
    with pytest.raises(FontError, match="--tags/--role: 'title'"):
        add_font(root, make_font(tmp_path / "p.ttf", family="Other"), [], ["title"])


def test_catalog_paths_cannot_escape(tmp_path: Path):
    root = tmp_path / "fonts"
    root.mkdir()
    fam = {"id": "x", "family": "X", "license": "user-supplied", "source": "user",
           "files": [{"path": "../outside.ttf", "weight": 400, "ass_name": "X", "ass_bold": False, "sha256": "0"}]}
    (root / "fonts.json").write_text(json.dumps({"version": 1, "families": [fam]}))
    with pytest.raises(FontError, match="relative"):
        load_catalog(root)
    os.symlink(tmp_path, root / "link")
    with pytest.raises(FontError, match="outside"):
        font_path(root, "link/x.ttf")


def test_find_and_pick(tmp_path: Path):
    root = tmp_path / "fonts"
    for style, weight in (("Regular", 400), ("Bold", 700)):
        add_font(root, make_font(tmp_path / f"{style}.ttf", family="Test Sans", style=style, weight=weight), [], [])
    add_font(root, make_font(tmp_path / "black.ttf", family="Test Sans Black", weight=900), [], [], family="Test Sans")
    cat = load_catalog(root)
    sans = find_family(cat, "test sans")
    assert [f.weight for f in sans.files] == [400, 700, 900]
    assert pick_file(sans, 700).ass_name == "Test Sans" and pick_file(sans, 700).ass_bold
    assert pick_file(sans, 800).ass_name == "Test Sans Black"  # ties go to the heavier weight
    assert find_family(cat, "TEST-SANS") is sans
    with pytest.raises(FontError, match="no font family 'Comic'.*known: Test Sans"):
        find_family(cat, "Comic")


def test_unsafe_font_names_are_refused(tmp_path: Path):
    evil = make_font(tmp_path / "evil.ttf", family="Evil,Font\nDialogue: 0,0:00:00.00,9:00:00.00,x,,0,0,0,,PWNED")
    with pytest.raises(FontError, match="unsafe family name"):
        font_info(evil.read_bytes())
    with pytest.raises(FontError, match="unsafe"):
        add_font(tmp_path / "fonts", evil, [], [])
    assert not (tmp_path / "fonts" / "user").exists()
