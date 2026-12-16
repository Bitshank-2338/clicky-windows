import time

import pytest

from tutor_features import journal


def test_journal_rows_and_fixed_review_schedule(tmp_path, monkeypatch):
    monkeypatch.setenv("CLICKY_DATA_DIR", str(tmp_path))
    now = time.time()
    entry_id = journal.log_qa("What is a closure?", "A function with captured state.",
        app_key="editor", provider="ollama", model="small")

    row = next(item for item in journal.entries_all() if item["id"] == entry_id)
    assert row["created_at"] <= row["next_review_at"] <= row["created_at"] + 86405
    assert [item["id"] for item in journal.entries_today()] == [entry_id]
    assert [item["id"] for item in journal.entries_this_week()] == [entry_id]
    assert journal.due_for_review() == []
    assert journal.due_for_review(-1) == []
    with pytest.raises(ValueError):
        journal.due_for_review(1.5)

    with journal._connect() as conn:
        conn.execute("UPDATE entries SET next_review_at = ? WHERE id = ?", (now - 1, entry_id))
    assert [item["id"] for item in journal.due_for_review(limit=1)] == [entry_id]

    journal.mark_reviewed(entry_id, correct=True)
    reviewed = next(item for item in journal.entries_all() if item["id"] == entry_id)
    assert reviewed["streak"] == 1
    assert abs(reviewed["next_review_at"] - (time.time() + 3 * 86400)) < 5

    journal.mark_reviewed(entry_id, correct=False)
    retried = next(item for item in journal.entries_all() if item["id"] == entry_id)
    assert retried["streak"] == 0
    assert abs(retried["next_review_at"] - (time.time() + 86400)) < 5


def test_journal_all_query_is_recognized():
    from tutor import is_journal_all

    assert is_journal_all("show me my journal")
    assert is_journal_all("open journal")
    assert not is_journal_all("what did I learn this week")
