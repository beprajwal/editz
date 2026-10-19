from pathlib import Path

import pytest
from pydantic import ValidationError

import editz.config as config_mod
from editz.config import Config, find_config_path, load_config


def test_defaults_when_file_missing(tmp_path: Path):
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg == Config()
    assert cfg.sdk.runtime == "auto"
    assert cfg.sdk.image == "editz-sdk:3.1.5"
    assert cfg.sdk.cpus == 8
    assert cfg.sdk.memory == "16g"
    assert cfg.sdk.gl == "xvfb"


def test_file_overrides_defaults(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nruntime = "docker"\ncpus = 4\ngl = "egl"\n')
    cfg = load_config(p)
    assert cfg.sdk.runtime == "docker"
    assert cfg.sdk.cpus == 4
    assert cfg.sdk.gl == "egl"
    assert cfg.sdk.memory == "16g"  # untouched default


def test_invalid_runtime_rejected(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nruntime = "lxc"\n')
    with pytest.raises(ValidationError):
        load_config(p)


@pytest.fixture
def isolated(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("EDITZ_CONFIG", raising=False)
    cwd = tmp_path / "cwd"
    repo = tmp_path / "repo"
    cwd.mkdir()
    repo.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(config_mod, "REPO_ROOT", repo)
    return cwd, repo


def test_find_config_none(isolated):
    assert find_config_path() is None
    assert load_config() == Config()


def test_env_var_wins(isolated, monkeypatch, tmp_path: Path):
    cwd, repo = isolated
    (cwd / "config.toml").write_text('[sdk]\ncpus = 2\n')
    env_cfg = tmp_path / "env.toml"
    env_cfg.write_text('[sdk]\ncpus = 3\n')
    monkeypatch.setenv("EDITZ_CONFIG", str(env_cfg))
    assert find_config_path() == env_cfg
    assert load_config().sdk.cpus == 3


def test_cwd_beats_repo_root(isolated):
    cwd, repo = isolated
    (cwd / "config.toml").write_text('[sdk]\ncpus = 2\n')
    (repo / "config.toml").write_text('[sdk]\ncpus = 5\n')
    assert load_config().sdk.cpus == 2


def test_repo_root_fallback(isolated):
    cwd, repo = isolated
    (repo / "config.toml").write_text('[sdk]\ncpus = 5\n')
    assert load_config().sdk.cpus == 5


def test_env_var_missing_file_raises(isolated, monkeypatch, tmp_path: Path):
    monkeypatch.setenv("EDITZ_CONFIG", str(tmp_path / "missing.toml"))
    with pytest.raises(FileNotFoundError):
        find_config_path()


@pytest.mark.parametrize("body", [
    '[sdk]\nbogus = 1\n',
    '[nope]\nx = 1\n',
    '[sdk]\ncpus = 0\n',
    '[sdk]\nmemory = "lots"\n',
    '[sdk]\nmemory = "16"\n',
])
def test_invalid_config_rejected(tmp_path: Path, body: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError):
        load_config(p)


def test_rosetta_default_false_and_settable(tmp_path: Path):
    assert Config().sdk.rosetta is False
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nrosetta = true\n')
    assert load_config(p).sdk.rosetta is True


def test_projects_root_default_under_repo(isolated):
    cwd, repo = isolated
    assert config_mod.projects_root(Config()) == repo / "projects"


def test_projects_root_from_config(isolated, tmp_path: Path):
    cwd, repo = isolated
    (repo / "config.toml").write_text(f'[paths]\nprojects_dir = "{tmp_path / "elsewhere"}"\n')
    assert config_mod.projects_root(load_config()) == tmp_path / "elsewhere"


def test_projects_root_relative_is_under_repo(isolated):
    cwd, repo = isolated
    (repo / "config.toml").write_text('[paths]\nprojects_dir = "work/projects"\n')
    assert config_mod.projects_root(load_config()) == repo / "work" / "projects"


def test_paths_rejects_unknown_key(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[paths]\nprojectsdir = "x"\n')
    with pytest.raises(ValidationError):
        load_config(p)


def test_analysis_sections_defaults():
    cfg = Config()
    assert (cfg.proxy.width, cfg.proxy.layout, cfg.proxy.fisheye_fov, cfg.proxy.sdk_fps) == (1920, "auto", 193.0, 10.0)
    assert (cfg.proxy.no_lrv, cfg.proxy.hwaccel) == ("insv", "auto")
    assert (cfg.candidates.top_n, cfg.candidates.min_len_s, cfg.candidates.max_len_s) == (40, 2.0, 8.0)
    assert (cfg.candidates.travel.look, cfg.candidates.action.gyro) == (0.40, 0.35)
    assert (cfg.music.jamendo_client_id, cfg.track.model, cfg.track.fps) == ("", "yolo26n.pt", 5.0)


def test_analysis_sections_override(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[proxy]\nlayout = "dfisheye"\n[candidates.travel]\ngyro = 0.1\nspeed = 0.1\nscene = 0.4\n'
                 'look = 0.4\n[music]\njamendo_client_id = "abc"\n')
    cfg = load_config(p)
    assert cfg.proxy.layout == "dfisheye" and cfg.music.jamendo_client_id == "abc"
    assert cfg.candidates.travel.scene == 0.4 and cfg.candidates.action.gyro == 0.35


@pytest.mark.parametrize("body", [
    '[proxy]\nwidth = 1921\n',
    '[proxy]\nlayout = "cube"\n',
    '[proxy]\nno_lrv = "studio"\n',
    '[candidates]\nmin_len_s = 9\n',
    '[candidates.travel]\ngyro = -1\nspeed = 0\nscene = 0\nlook = 1\n',
    '[candidates.travel]\nscene = 1\n',  # the four weights go together
    '[track]\nconf = 2\n',
])
def test_analysis_sections_rejected(tmp_path: Path, body: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError):
        load_config(p)


def test_music_and_models_roots(isolated):
    cwd, repo = isolated
    assert config_mod.music_root(Config()) == repo / "music"
    assert config_mod.models_root(Config()) == repo / "models"
    (repo / "config.toml").write_text('[paths]\nmusic_dir = "lib/music"\nmodels_dir = "/opt/models"\n')
    cfg = load_config()
    assert config_mod.music_root(cfg) == repo / "lib" / "music"
    assert config_mod.models_root(cfg) == Path("/opt/models")


def test_beat_backend_setting(tmp_path: Path):
    assert load_config(tmp_path / "nope.toml").music.beat_backend == "auto"
    p = tmp_path / "config.toml"
    p.write_text('[music]\nbeat_backend = "librosa"\n')
    assert load_config(p).music.beat_backend == "librosa"
    p.write_text('[music]\nbeat_backend = "aubio"\n')
    with pytest.raises(ValidationError):
        load_config(p)
