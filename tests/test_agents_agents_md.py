"""P4-I4: editz's part of AGENTS.md is a managed block between explicit markers. Re-exporting replaces only what
is between them: user text before or after (H1 or H2 headings alike) is never touched, and re-running is stable."""
from pathlib import Path

from editz.agents.defs import BEGIN, END, merged_agents_md, session_text


def test_reexport_preserves_user_h1_section_after_editz(tmp_path: Path):  # the reviewer's repro
    p = tmp_path / "AGENTS.md"
    own = session_text("AGENTS.md")
    user_section = "\n# Deployment policy\nDo not publish or deploy without my explicit approval.\n"
    p.write_text(own + user_section)
    merged = merged_agents_md(p)
    assert user_section.strip() in merged, "re-export deleted the user-authored heading and instructions"
    p.write_text(merged)
    assert merged_agents_md(p) == merged


def test_content_before_and_after_with_h1_and_h2_headings_survives(tmp_path: Path):
    p = tmp_path / "AGENTS.md"
    before = "# My project\n\n## Style\nTabs.\n\n"
    after = "\n\n## Release\nTag by hand.\n\n# Deployment policy\nAsk first.\n"
    p.write_text(before + session_text("AGENTS.md").replace("Start the session", "OLD TEXT. Start the session")
                 + after)
    merged = merged_agents_md(p)
    assert merged.startswith(before) and merged.endswith(after)
    assert "OLD TEXT" not in merged and merged.count(BEGIN) == 1 and merged.count(END) == 1
    p.write_text(merged)
    assert merged_agents_md(p) == merged


def test_without_markers_the_block_is_appended_and_nothing_is_lost(tmp_path: Path):
    p = tmp_path / "AGENTS.md"
    mine = "# AGENTS.md\n\n## editz agents in a Codex session (interactive mode)\nmy own notes under that name\n"
    p.write_text(mine)
    merged = merged_agents_md(p)
    assert merged.startswith(mine.rstrip("\n")) and session_text("AGENTS.md").rstrip("\n") in merged
    p.write_text(merged)
    assert merged_agents_md(p) == merged
    p.write_text("# Mine\n" + BEGIN + " broken, no end marker\nkeep me\n")  # an unclosed block is not touched
    assert "keep me" in merged_agents_md(p)


def test_a_new_file_gets_a_title_and_the_block(tmp_path: Path):
    text = merged_agents_md(tmp_path / "AGENTS.md")
    assert text.startswith("# AGENTS.md\n\n" + BEGIN) and text.rstrip().endswith(END)
