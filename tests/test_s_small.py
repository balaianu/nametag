"""S1, S3, S8: lookup ranking, tilde expansion, recall bounds."""

import pytest

from nametag.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_exact_name_ranks_above_note_matches(store):
    # Zed himself introduced long ago; a newer entity whose notes mention
    # 'Zed' must not bury him
    zed = store.introduce("github", "zed-gh", "Zed", "human")
    other = store.introduce("github", "o-gh", "Otto", "human")
    store.note(other["uuid"], "worked with Zed on the migration")
    hits = store.lookup("Zed")
    assert hits[0]["uuid"] == zed["uuid"]
    assert any(h["uuid"] == other["uuid"] for h in hits)


def test_name_matches_rank_above_note_only_matches(store):
    zeno = store.introduce("github", "ze-gh", "Zeno", "human")
    other = store.introduce("github", "o2-gh", "Otto", "human")
    store.note(other["uuid"], "Zeno was there")
    hits = store.lookup("Zeno")
    assert hits[0]["uuid"] == zeno["uuid"]


def test_recall_notes_capped_with_total(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    for i in range(60):
        store.note(ent["uuid"], f"note number {i}")
    rec = store.recall(ent["uuid"])
    assert len(rec["notes"]) <= 50
    assert rec.get("notes_total") == 60
    # most recent survive — the cap drops the oldest, not the newest
    assert any("59" in n["text"] for n in rec["notes"])


def test_tilde_expanded_in_override(tmp_path, monkeypatch):
    monkeypatch.setenv("NAMETAG_DB", "~/nt-tilde-check.db")
    from pathlib import Path

    from nametag.server import resolve_db_env
    resolved = resolve_db_env()
    assert "~" not in str(resolved)
    assert resolved == Path.home() / "nt-tilde-check.db"
