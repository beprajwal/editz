import pytest
from pydantic import ValidationError

from editz.config import AgentConfig, Config, load_config


def test_agent_defaults_follow_the_spec():
    a = Config().agents
    assert a.director.model == "claude-opus-5-5" and a.director.effort == "high"
    assert {a.scout.model, a.colorist.model, a.cameraman.model, a.qa.model} == {"claude-sonnet-5-5"}
    assert a.redo_limit == 2 and a.hook_max_s == 2.5 and a.length_tolerance_s == 5.0
    assert a.max_usd_per_run == 5.0 and Config().run.length_s == 30.0 and Config().run.reels == 1


def test_agents_are_configurable_in_toml(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[agents]\nmax_usd_per_run = 2.5\n[agents.qa]\nmodel = "claude-opus-5-5"\nmax_images = 30\n'
                 '[run]\nlength_s = 20\nreels = 3\n')
    cfg = load_config(p)
    assert cfg.agents.max_usd_per_run == 2.5 and cfg.agents.qa.model == "claude-opus-5-5"
    assert cfg.agents.qa.max_images == 30 and cfg.agents.qa.max_turns == 8
    assert (cfg.run.length_s, cfg.run.reels) == (20, 3)


@pytest.mark.parametrize("bad", [{"model": "Claude Opus"}, {"model": "x", "effort": "huge"},
                                 {"model": "x", "max_images": 101}, {"model": "x", "max_usd": 0},
                                 {"model": "x", "surprise": 1}])
def test_bad_agent_settings_are_rejected(bad):
    with pytest.raises(ValidationError):
        AgentConfig(**bad)


def test_price_table_covers_the_default_models():
    prices = Config().agents.prices
    a = Config().agents
    for model in {a.director.model, a.scout.model, a.colorist.model, a.cameraman.model, a.qa.model}:
        assert prices[model].input > 0 and prices[model].output > prices[model].input
    assert prices["claude-opus-5-5"].input == 4.0 and prices["claude-sonnet-5-5"].output == 10.0
