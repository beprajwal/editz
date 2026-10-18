"""`editz fonts sync` against a fake google/fonts (mocked HTTP), plus an opt-in real download."""
import os
from pathlib import Path

import pytest
from fontfix import make_font

from editz.fonts import (
    CURATED, GOOGLE_FONTS_COMMIT, Curated, CuratedFile, FontError, add_font, find_family, font_path, load_catalog,
    parse_metadata, sha256_bytes, sync_fonts,
)

METADATA = 'name: "Test Sans"\ndesigner: "Someone"\nlicense: "OFL"\ncategory: "SANS_SERIF"\n' \
           'fonts {\n  name: "Test Sans"\n  copyright: "Copyright 2026 The \\"Test\\" Authors"\n}\n'


@pytest.fixture
def repo(tmp_path: Path):
    """A fake google/fonts folder: a static family and a variable one, plus a getter that records calls."""
    src = tmp_path / "gf"
    src.mkdir()
    static = make_font(src / "TestDisplay-Regular.ttf", family="Test Display").read_bytes()
    var = make_font(src / "TestSans[wght].ttf", family="Test Sans", variable=True).read_bytes()
    files = {"ofl/testdisplay/TestDisplay-Regular.ttf": static, "ofl/testsans/TestSans[wght].ttf": var,
             "ofl/testdisplay/METADATA.pb": METADATA.encode(), "ofl/testsans/METADATA.pb": METADATA.encode(),
             "ofl/testdisplay/OFL.txt": b"SIL OPEN FONT LICENSE", "ofl/testsans/OFL.txt": b"SIL OPEN FONT LICENSE"}
    curated = (
        Curated("test-display", "Test Display", "ofl/testdisplay",
                (CuratedFile("TestDisplay-Regular.ttf", sha256_bytes(static)),), ("bold",), ("display",)),
        Curated("test-sans", "Test Sans", "ofl/testsans",
                (CuratedFile("TestSans[wght].ttf", sha256_bytes(var), (400, 700, 900)),), ("minimal",), ("body",)),
    )
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        prefix = f"https://raw.githubusercontent.com/google/fonts/{GOOGLE_FONTS_COMMIT}/"
        assert url.startswith(prefix)
        return files[url.removeprefix(prefix)]

    return curated, get, calls, files


def test_curated_set_matches_spec():
    assert [c.family for c in CURATED] == [
        "Bebas Neue", "Anton", "Archivo Black", "Oswald", "Bungee", "Montserrat", "Poppins", "Inter",
        "Space Grotesk", "Syne", "Playfair Display", "DM Serif Display", "Abril Fatface", "Caveat",
        "Permanent Marker", "Pacifico", "Lobster", "Righteous"]
    assert len(GOOGLE_FONTS_COMMIT) == 40
    for c in CURATED:
        assert c.folder.split("/")[0] == ("apache" if c.license == "Apache-2.0" else "ofl")
        assert c.tags and c.roles and all(len(f.sha256) == 64 for f in c.files)
    assert next(c for c in CURATED if c.id == "permanent-marker").license == "Apache-2.0"


def test_parse_metadata():
    assert parse_metadata(METADATA) == ("sans_serif", 'Copyright 2026 The "Test" Authors')
    assert parse_metadata("") == (None, "")


def test_sync_installs_verifies_and_is_idempotent(tmp_path: Path, repo):
    curated, get, calls, _ = repo
    root = tmp_path / "fonts"
    report = sync_fonts(root, get=get, curated=curated)
    assert report.installed == ["test-display", "test-sans"]
    cat = load_catalog(root)
    assert cat.google_fonts_commit == GOOGLE_FONTS_COMMIT
    sans = find_family(cat, "test sans")
    assert [(f.weight, f.ass_name, f.ass_bold) for f in sans.files] == [
        (400, "Test Sans", False), (700, "Test Sans", True), (900, "Test Sans Black", False)]
    assert sans.files[0].path == "google/test-sans/TestSans-Regular.ttf"
    assert sans.files[1].instance == {"wght": 700.0}
    assert (sans.license, sans.category, sans.copyright) == ("OFL-1.1", "sans_serif", 'Copyright 2026 The "Test" Authors')
    assert (root / sans.license_file).read_text() == "SIL OPEN FONT LICENSE"
    for f in sans.files:
        assert sha256_bytes(font_path(root, f.path).read_bytes()) == f.sha256
    assert sorted(p.name for p in root.iterdir()) == ["fonts.json", "google"]  # no staging left behind
    n = len(calls)
    assert sync_fonts(root, get=get, curated=curated).unchanged == ["test-display", "test-sans"]
    assert len(calls) == n  # nothing downloaded the second time
    font_path(root, sans.files[0].path).write_bytes(b"corrupt")
    assert sync_fonts(root, get=get, curated=curated).installed == ["test-sans"]  # repaired


def test_sync_refuses_a_tampered_download(tmp_path: Path, repo):
    curated, get, _, files = repo
    root = tmp_path / "fonts"
    sync_fonts(root, get=get, curated=curated)
    before = (root / "google/test-display/TestDisplay-Regular.ttf").read_bytes()
    files["ofl/testdisplay/TestDisplay-Regular.ttf"] = b"evil" + before[4:]
    with pytest.raises(FontError, match="sha256 mismatch"):
        sync_fonts(root, get=get, curated=curated, force=True)
    assert (root / "google/test-display/TestDisplay-Regular.ttf").read_bytes() == before  # old install intact
    assert not [p for p in root.iterdir() if p.name.startswith(".")]


def test_sync_keeps_user_fonts_and_protects_synced_names(tmp_path: Path, repo):
    curated, get, _, _ = repo
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "mine.ttf", family="Mine"), ["calm"], ["body"])
    sync_fonts(root, get=get, curated=curated)
    assert {f.id for f in load_catalog(root).families} == {"mine", "test-display", "test-sans"}
    with pytest.raises(FontError, match="synced Google Fonts family"):
        add_font(root, make_font(tmp_path / "s.ttf", family="Test Sans"), [], [])


@pytest.mark.network
@pytest.mark.skipif(not os.environ.get("EDITZ_NETWORK_TESTS"), reason="set EDITZ_NETWORK_TESTS=1")
def test_real_sync_of_the_curated_set(tmp_path: Path):
    """Downloads ~10 MB from GitHub at the pinned commit and checks every pinned sha256 (about a minute)."""
    root = tmp_path / "fonts"
    report = sync_fonts(root)
    assert len(report.installed) == len(CURATED)
    cat = load_catalog(root)
    assert [f.ass_name for f in find_family(cat, "Montserrat").files][-1] == "Montserrat Black"
    assert find_family(cat, "Permanent Marker").license == "Apache-2.0"
