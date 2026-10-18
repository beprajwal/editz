"""`editz fonts sync` against a fake google/fonts (mocked HTTP), plus an opt-in real download."""
import os
from dataclasses import replace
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
        assert len(c.meta_sha256) == 64 and len(c.license_sha256) == 64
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
    assert sorted(p.name for p in root.iterdir()) == [".catalog.lock", "fonts.json", "google"]  # no staging left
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
    assert not [p for p in root.iterdir() if p.name.startswith(".") and p.name != ".catalog.lock"]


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


def test_sync_verifies_metadata_and_licence_hashes(tmp_path: Path, repo):
    curated, get, _, files = repo
    pinned = tuple(replace(c, meta_sha256=sha256_bytes(files[f"{c.folder}/METADATA.pb"]),
                           license_sha256=sha256_bytes(files[f"{c.folder}/OFL.txt"])) for c in curated)
    sync_fonts(tmp_path / "ok", get=get, curated=pinned)
    files["ofl/testsans/OFL.txt"] = b"Not the licence"
    with pytest.raises(FontError, match="OFL.txt: sha256 mismatch"):
        sync_fonts(tmp_path / "bad", get=get, curated=pinned)
    files["ofl/testsans/OFL.txt"] = b"SIL OPEN FONT LICENSE"
    files["ofl/testsans/METADATA.pb"] = b"tampered"
    with pytest.raises(FontError, match="METADATA.pb: sha256 mismatch"):
        sync_fonts(tmp_path / "bad2", get=get, curated=pinned)


def test_sync_never_replaces_a_user_family(tmp_path: Path, repo):
    curated, get, calls, _ = repo
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "t.ttf", family="Test Sans"), [], [])
    with pytest.raises(FontError, match="your font family 'Test Sans'"):
        sync_fonts(root, get=get, curated=curated)
    assert calls == [] and find_family(load_catalog(root), "test sans").source == "user"


def test_add_font_conflict_writes_nothing(tmp_path: Path, repo):
    curated, get, _, _ = repo
    root = tmp_path / "fonts"
    sync_fonts(root, get=get, curated=curated)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
    with pytest.raises(FontError, match="synced Google Fonts family"):
        add_font(root, make_font(tmp_path / "s.ttf", family="Test Sans"), [], [])
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == before


def test_sync_passes_max_opsz_for_display_families(tmp_path: Path, repo, monkeypatch):
    curated, get, _, _ = repo
    seen = []
    import editz.fonts as fonts_mod
    real = fonts_mod.instantiate
    monkeypatch.setattr(fonts_mod, "instantiate", lambda d, f, w, opsz=None: (seen.append(opsz), real(d, f, w, opsz))[1])
    sync_fonts(tmp_path / "f", get=get, curated=(replace(curated[1], roles=("display",)),))
    assert seen and all(o == float("inf") for o in seen)
    seen.clear()
    sync_fonts(tmp_path / "g", get=get, curated=(curated[1],))  # body only: default optical size
    assert seen and all(o is None for o in seen)


def test_instantiate_opsz_clamps_into_the_axis(tmp_path: Path):
    from editz.fonts import font_info, instantiate
    var = make_font(tmp_path / "v.ttf", family="Test Sans", variable=True, opsz_axis=True).read_bytes()
    assert font_info(instantiate(var, "Test Sans", 400, opsz=float("inf")))["variable"] is False
    assert font_info(instantiate(var, "Test Sans", 400, opsz=1))["legacy_family"] == "Test Sans"


def test_downloads_are_https_github_only_and_capped(monkeypatch):
    import io

    import editz.fonts as fonts_mod
    with pytest.raises(FontError, match="only allowed from"):
        fonts_mod.http_get("https://evil.example/x.ttf")
    with pytest.raises(FontError, match="only allowed from"):
        fonts_mod.http_get("http://raw.githubusercontent.com/x")
    with pytest.raises(FontError, match="only allowed from"):
        fonts_mod._SafeRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/y")

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()

    monkeypatch.setattr(fonts_mod, "MAX_DOWNLOAD", 10)
    monkeypatch.setattr(fonts_mod, "_open_url", lambda req: Resp(b"x" * 50))
    with pytest.raises(FontError, match="larger than"):
        fonts_mod.http_get("https://raw.githubusercontent.com/google/fonts/x")


def test_changed_instancing_params_trigger_reinstall(tmp_path: Path, repo):
    curated, get, calls, _ = repo
    root = tmp_path / "fonts"
    sync_fonts(root, get=get, curated=curated)
    n = len(calls)
    assert sync_fonts(root, get=get, curated=curated).unchanged == ["test-display", "test-sans"]
    changed = (curated[0], replace(curated[1], roles=("display",)))  # display -> opsz=max: different instancing
    report = sync_fonts(root, get=get, curated=changed)
    assert report.installed == ["test-sans"] and report.unchanged == ["test-display"] and len(calls) > n
    cur2 = replace(curated[1], files=(replace(curated[1].files[0], instances=(400, 700)),))
    assert sync_fonts(root, get=get, curated=(curated[0], cur2)).installed == ["test-sans"]  # new weights
