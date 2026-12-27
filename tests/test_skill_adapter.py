"""Skill sync: every runtime folder, the shared ~/.agents one included, follows vault/Skills."""
import pytest

import skill_adapter as sa


@pytest.fixture
def vault(tmp_path):
    src = tmp_path / "vault" / "Skills"
    (src / "bundles" / "kit").mkdir(parents=True)
    (src / "bundles" / "kit" / "SKILL.md").write_text("---\nname: kit\ndescription: Kit\n---\nv1\n", encoding="utf-8")
    (src / "flat.md").write_text("---\nname: flat\ndescription: Flat\n---\nnew text\n", encoding="utf-8")
    (src / "only-claude.md").write_text("---\nname: only-claude\ndescription: C\ntargets: [claude]\n---\nx\n", encoding="utf-8")
    (src / "for-codex.md").write_text("---\nname: for-codex\ndescription: X\ntargets: [codex]\n---\nx\n", encoding="utf-8")
    (src / "store-memory.md").write_text("---\nname: store-memory\ndescription: tool\n---\nx\n", encoding="utf-8")
    return src


@pytest.fixture
def agents(tmp_path, monkeypatch):
    root = tmp_path / "home" / ".agents" / "skills"
    root.mkdir(parents=True)
    monkeypatch.setattr(sa.ADAPTERS["agents"], "target_root", root)
    return root


def sync(vault, **kw):
    return sa.sync_skills(runtimes=["agents"], source=vault, verbose=False, **kw)


def test_stale_copy_is_refreshed(vault, agents):
    (agents / "flat").mkdir()
    (agents / "flat" / "SKILL.md").write_text(f"---\nname: flat\ndescription: Flat\n---\n{sa._AUTOGEN_COMMENT}\n\nold text\n", encoding="utf-8")
    sync(vault)
    text = (agents / "flat" / "SKILL.md").read_text(encoding="utf-8")
    assert "new text" in text and "old text" not in text
    assert {r.action for r in sync(vault)["agents"]} == {"unchanged"}


def test_targets_and_tool_descriptors(vault, agents):
    sync(vault)
    assert (agents / "for-codex" / "SKILL.md").is_file()
    assert not (agents / "only-claude").exists()
    assert not (agents / "store-memory").exists()


def test_hand_installed_and_linked_skills_are_left_alone(vault, agents, tmp_path):
    (agents / "flat").mkdir()
    (agents / "flat" / "SKILL.md").write_text("---\nname: flat\ndescription: mine\n---\nby hand\n", encoding="utf-8")
    live = tmp_path / "live-kit"
    live.mkdir()
    (live / "SKILL.md").write_text("live\n", encoding="utf-8")
    (agents / "kit").symlink_to(live, target_is_directory=True)
    sync(vault)
    assert "by hand" in (agents / "flat" / "SKILL.md").read_text(encoding="utf-8")
    assert (agents / "kit").is_symlink() and (live / "SKILL.md").read_text(encoding="utf-8") == "live\n"


def test_bundle_is_copied_then_kept_current(vault, agents):
    sync(vault)
    assert (agents / "kit" / sa._BUNDLE_MARKER).is_file()
    (vault / "bundles" / "kit" / "SKILL.md").write_text("---\nname: kit\ndescription: Kit\n---\nv2\n", encoding="utf-8")
    sync(vault)
    assert "v2" in (agents / "kit" / "SKILL.md").read_text(encoding="utf-8")


def test_dry_run_writes_nothing(vault, agents):
    sync(vault, dry_run=True)
    assert list(agents.iterdir()) == []
