"""Several AIs write the same notes. None of them may erase what another one left."""
import subprocess
import sys
from pathlib import Path

from context_state import (EARLIER_KEPT, read_handoff, read_working_set, record_handoff, update_working_set,
                           verify_vault_file, write_markdown)

ENGINE = Path(__file__).resolve().parent.parent / "engine"
HANDOFF = "Core/SESSION_HANDOFF.md"


def test_a_new_handoff_keeps_the_one_from_another_chat(tmp_path):
    record_handoff(tmp_path, summary="Rowing test tomorrow.", next_actions=["Wake the PM5"], risks=["Radio untested"], source="claude")
    record_handoff(tmp_path, summary="Version 2.4.0 is out.", next_actions=["Build the installer"], source="codex")
    now = read_handoff(tmp_path)
    assert now["summary"] == "Version 2.4.0 is out." and now["next_actions"] == ["Build the installer"]
    assert "Radio untested" not in " ".join(now["risks"])        # one chat's risks are not the other's
    assert len(now["earlier"]) == 1
    for kept in ("claude", "Rowing test tomorrow.", "- Wake the PM5", "- Radio untested"):
        assert kept in now["earlier"][0]


def test_what_a_person_wrote_in_the_handoff_stays(tmp_path):
    write_markdown(tmp_path, HANDOFF, {"updated_by": "me"}, "# Session Handoff\n\n## My own list\n- call Ana\n\nfree text")
    record_handoff(tmp_path, summary="## Done\nAll good")
    text = (tmp_path / HANDOFF).read_text(encoding="utf-8")
    assert "- call Ana" in text and "free text" in text and "My own list" in text
    assert read_handoff(tmp_path)["summary"] == "#### Done\nAll good"


def test_old_handoffs_move_to_the_archive_whole(tmp_path):
    for i in range(EARLIER_KEPT + 4):
        record_handoff(tmp_path, summary=f"job {i:02d} done", next_actions=[f"step {i:02d}"])
    page = (tmp_path / HANDOFF).read_text(encoding="utf-8")
    kept = (tmp_path / "Archive/replaced/Core-SESSION_HANDOFF.md").read_text(encoding="utf-8")
    for i in range(EARLIER_KEPT + 4):
        assert (page + kept).count(f"job {i:02d} done") == 1 and (page + kept).count(f"- step {i:02d}") == 1
    assert kept.index("job 00") < kept.index("job 01") < kept.index("job 02")
    assert page.index("job 11") < page.index("job 10") < page.index("job 03")


def test_an_empty_handoff_changes_nothing(tmp_path):
    record_handoff(tmp_path, summary="first")
    before = (tmp_path / HANDOFF).read_text(encoding="utf-8")
    try:
        record_handoff(tmp_path, summary="  ")
    except ValueError:
        pass
    assert (tmp_path / HANDOFF).read_text(encoding="utf-8") == before


def test_the_replaced_working_set_is_kept(tmp_path):
    update_working_set(tmp_path, mission="Row 2k", priorities=["sleep"], source="claude")
    assert not (tmp_path / "Archive/replaced").exists()        # the empty template is not worth keeping
    update_working_set(tmp_path, mission="Ship it", source="codex")
    now = read_working_set(tmp_path)
    assert now["mission"] == "Ship it" and now["priorities"] == ["sleep"]
    kept = (tmp_path / "Archive/replaced/Core-ACTIVE_CONTEXT.md").read_text(encoding="utf-8")
    assert "Row 2k" in kept and "claude" in kept


def test_ten_programs_writing_together_lose_nothing(tmp_path):
    code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from context_state import record_handoff\n"
            "for n in range(3): record_handoff(Path(sys.argv[2]), summary=f'work {sys.argv[3]}-{n}.', source='ai' + sys.argv[3])")
    jobs = [subprocess.Popen([sys.executable, "-c", code, str(ENGINE), str(tmp_path), str(i)]) for i in range(10)]
    assert [job.wait(60) for job in jobs] == [0] * 10
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*HANDOFF.md"))
    for i in range(10):
        for n in range(3):
            assert text.count(f"work {i}-{n}.") == 1


def test_verifying_a_file_keeps_its_text(tmp_path):
    (tmp_path / "note.md").write_text("# Hello\n\nbody\n", encoding="utf-8")
    verify_vault_file(tmp_path, relative_path="note.md")
    text = (tmp_path / "note.md").read_text(encoding="utf-8")
    assert "# Hello\n\nbody" in text and "last_verified" in text
