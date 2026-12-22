"""Round-two review: atomic migration, backup discipline, redaction
completeness, enum honesty, doctor truth."""

import json
import sqlite3

import pytest

from nametag.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def _make_v1_db(db):
    """A database as v0.3.2 would leave it: no provenance columns."""
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE nametags (uuid TEXT PRIMARY KEY, kind TEXT, to_self TEXT,"
                 " name TEXT, bio TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE accounts (uuid TEXT PRIMARY KEY, nametag TEXT, platform TEXT,"
                 " platform_id TEXT, provenance TEXT, first_seen TEXT, last_seen TEXT)")
    conn.execute("CREATE TABLE events (uuid TEXT, type TEXT, payload TEXT, created_at TEXT)")
    conn.execute("INSERT INTO nametags VALUES ('e1','human',NULL,'Ana',NULL,'2025-01-01')")
    conn.execute("INSERT INTO events VALUES ('ev1','introduced',?, '2025-01-01')",
                 (json.dumps({"entity": "e1", "provenance": "reported", "reporter": None}),))
    conn.commit()
    conn.close()


def test_interrupted_migration_rolls_back_completely(tmp_path, monkeypatch):
    # F2: fail the backfill halfway — the column must NOT survive either
    db = tmp_path / "m.db"
    _make_v1_db(db)
    real_alter = Store._alter_add
    calls = {"n": 0}

    def exploding_alter(self, table, column_def):
        calls["n"] += 1
        real_alter(self, table, column_def)
        if column_def.startswith("reporter"):
            raise RuntimeError("simulated crash mid-migration")

    monkeypatch.setattr(Store, "_alter_add", exploding_alter)
    with pytest.raises(RuntimeError):
        Store(db)
    monkeypatch.undo()
    # the database must be as it was: no provenance column at all
    conn = sqlite3.connect(str(db))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(nametags)")}
    conn.close()
    assert "provenance" not in cols


def test_interrupted_migration_retries_next_open(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    _make_v1_db(db)
    real_alter = Store._alter_add

    def exploding_alter(self, table, column_def):
        real_alter(self, table, column_def)
        if column_def.startswith("reporter"):
            raise RuntimeError("boom")

    monkeypatch.setattr(Store, "_alter_add", exploding_alter)
    with pytest.raises(RuntimeError):
        Store(db)
    monkeypatch.undo()
    s = Store(db)  # clean open: migration completes fully
    row = s.conn.execute("SELECT provenance FROM nametags WHERE uuid = 'e1'").fetchone()
    assert row["provenance"] == "reported"
    s.close()


def test_no_backup_for_brand_new_database(tmp_path):
    path = tmp_path / "fresh.db"
    Store(path).close()
    assert not list(tmp_path.glob("fresh.db.pre-*"))


def test_pure_collision_does_not_backup_every_open(tmp_path):
    db = tmp_path / "c.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE nametags (uuid TEXT PRIMARY KEY, kind TEXT, to_self TEXT,"
                 " name TEXT, bio TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE accounts (uuid TEXT PRIMARY KEY, nametag TEXT, platform TEXT,"
                 " platform_id TEXT, provenance TEXT, first_seen TEXT, last_seen TEXT)")
    conn.execute("INSERT INTO nametags VALUES ('e1','human',NULL,'Aster',NULL,'2025-01-01')")
    conn.execute("INSERT INTO nametags VALUES ('e2','human',NULL,'Bryn',NULL,'2025-01-01')")
    conn.execute("INSERT INTO accounts VALUES"
                 " ('a1','e1','GitHub','shared','observed','2025-01-01','2025-01-01')")
    conn.execute("INSERT INTO accounts VALUES"
                 " ('a2','e2','github','shared','observed','2025-01-01','2025-01-01')")
    conn.commit()
    conn.close()
    for _ in range(3):
        Store(db).close()
    # the first open schema-migrates and backs up once — that copy is the
    # point of the design. What a pure collision must never do is trigger
    # casefix copies: the fork cannot be repaired by rewriting rows.
    assert not list(tmp_path.glob("c.db.pre-casefix-*"))
    assert len(list(tmp_path.glob("c.db.pre-migration-*"))) == 1


def test_forgetting_redacts_provenance_strengthened_subject(store):
    ent = store.introduce("github", "secret-handle-99", "Vesna", "human",
                          provenance="reported", reporter_ref="owner")
    store.observe("github", "secret-handle-99")
    # the strengthening event carries 'github/secret-handle-99' in subject
    store.forget_entity(ent["uuid"])
    blob = json.dumps([e["payload"] for e in store.events(limit=100)])
    assert "secret-handle-99" not in blob
    raw = open(store.db_path, "rb").read()
    assert b"secret-handle-99" not in raw


def test_collision_event_carries_no_handle(store):
    a = store.introduce("github", "shared-handle-x", "Aster", "human")
    b = store.introduce("telegram", "t", "Bryn", "human")
    store.conn.execute("UPDATE accounts SET platform = 'GitHub' WHERE nametag = ?", (a["uuid"],))
    store.conn.execute(
        "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
        " first_seen, last_seen) VALUES ('fk', ?, 'github', 'shared-handle-x',"
        " 'observed', '2025-01-01', '2025-01-01')", (b["uuid"],))
    store.conn.commit()
    store.close()
    s = Store(store.db_path)
    evts = s.events(type_="platform_case_collision")
    assert evts, "collision must journal"
    assert "shared-handle-x" not in json.dumps(evts[0]["payload"])
    # and forgetting one side leaves no handle anywhere
    s.forget_entity(b["uuid"])
    blob = json.dumps([e["payload"] for e in s.events(limit=100)])
    assert "shared-handle-x" not in blob
    s.close()


def test_second_fork_same_platform_journaled(store, tmp_path):
    # two DISTINCT cross-entity forks on the same platform must each journal
    for plat_id, suffix in (("shared-1", "1"), ("shared-2", "2")):
        a = store.introduce("github", plat_id, f"Aster{suffix}", "human")
        b = store.introduce("telegram", f"tg-{suffix}", f"Bryn{suffix}", "human")
        store.conn.execute("UPDATE accounts SET platform = 'GitHub' WHERE nametag = ?",
                           (a["uuid"],))
        store.conn.execute(
            "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
            " first_seen, last_seen) VALUES (?, ?, 'github', ?, 'observed',"
            " '2025-01-01', '2025-01-01')",
            (f"fk-{suffix}", b["uuid"], plat_id))
        store.conn.commit()
    store.close()
    s = Store(store.db_path)
    assert len(s.events(type_="platform_case_collision")) == 2
    s.close()


def test_graduate_to_stranger_over_mcp(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    store.graduate(ent["uuid"], "familiar")
    store.graduate(ent["uuid"], "stranger")
    assert store.recall(ent["uuid"])["relation"] == "stranger"


def test_forget_entity_returns_backup_paths(store, tmp_path):
    # seed a backup file next to the collection
    backup = tmp_path / "test.db.pre-migration-20250101-000000"
    backup.write_bytes(b"x")
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    out = store.forget_entity(ent["uuid"])
    assert any("pre-migration" in p for p in out.get("backup_files", []))


def test_recall_caps_total_note_bytes(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    for _i in range(30):
        store.note(ent["uuid"], "x" * 1000)  # 30 KB total
    out = store.recall(ent["uuid"])
    total = sum(len(n["text"]) for n in out["notes"])
    assert total <= 8192 + 1000  # one note may straddle the boundary
    assert len(out["notes"]) < 30
    assert out.get("notes_truncated") is True


def test_recall_pages_back_to_oldest(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    for i in range(60):
        store.note(ent["uuid"], f"memory {i:02d}")
    first_page = store.recall(ent["uuid"])
    assert len(first_page["notes"]) == 50
    nxt = first_page["notes_next_offset"]
    second_page = store.recall(ent["uuid"], notes_offset=nxt)
    texts = {n["text"] for n in second_page["notes"]}
    assert "memory 00" in texts  # the oldest note is reachable
    # and reachable means forgettable
    target = next(n for n in second_page["notes"] if n["text"] == "memory 00")
    store.forget_note(target["uuid"])
    assert "memory 00" not in {
        n["text"] for n in store.recall(ent["uuid"], notes_offset=nxt)["notes"]
    }


def test_read_tools_annotated_read_only():
    import asyncio

    from nametag.server import mcp
    tools = asyncio.run(mcp.list_tools())
    by_name = {t.name: t for t in tools}
    for verb in ("resolve", "recall", "lookup", "events", "list_entities"):
        ann = by_name[verb].annotations
        assert ann is not None and ann.read_only_hint is True, verb


def _v1_with_mixed_case(db):
    """A v0.3.2 database holding one lone mixed-case account."""
    import sqlite3 as sq
    conn = sq.connect(str(db))
    conn.execute("CREATE TABLE nametags (uuid TEXT PRIMARY KEY, kind TEXT, to_self TEXT,"
                 " name TEXT, bio TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE accounts (uuid TEXT PRIMARY KEY, nametag TEXT, platform TEXT,"
                 " platform_id TEXT, provenance TEXT, first_seen TEXT, last_seen TEXT)")
    conn.execute("CREATE TABLE events (uuid TEXT, type TEXT, payload TEXT, created_at TEXT)")
    conn.execute("INSERT INTO nametags VALUES ('e1','human',NULL,'Aster',NULL,'2025-01-01')")
    conn.execute("INSERT INTO accounts VALUES"
                 " ('a1','e1','GitHub','x','observed','2025-01-01','2025-01-01')")
    conn.commit()
    conn.close()


def test_rotation_never_touches_user_named_files(tmp_path):
    # G1: files the owner made themselves sit beside the collection under
    # similar names — no migration behavior may ever delete them
    db = tmp_path / "n.db"
    _v1_with_mixed_case(db)
    for user_file in ("n.db.backup-2025-my-own", "n.db.backup-before-trip",
                      "n.db.backup-mine", "n.db.pre-migration-notes.txt"):
        (tmp_path / user_file).write_bytes(b"mine")
    for _ in range(4):
        Store(db).close()
    for user_file in ("n.db.backup-2025-my-own", "n.db.backup-before-trip",
                      "n.db.backup-mine", "n.db.pre-migration-notes.txt"):
        assert (tmp_path / user_file).read_bytes() == b"mine", user_file


def test_schema_backup_survives_later_casefix_opens(tmp_path):
    # G1: the original-upgrade copy is the only pre-migration state in
    # existence — later case-fixups must not evict or replace it
    db = tmp_path / "n.db"
    _v1_with_mixed_case(db)
    Store(db).close()  # schema migration: backup taken
    schema_copies = list(tmp_path.glob("n.db.pre-migration-*"))
    assert len(schema_copies) == 1
    # an outdated server writes mixed case again, repeatedly
    import sqlite3 as sq
    for i in range(4):
        conn = sq.connect(str(db))
        conn.execute("INSERT INTO accounts VALUES (?, 'e1', 'GitHub', ?, 'observed',"
                     " NULL, '2025-01-01', '2025-01-01')", (f"ax{i}", f"handle{i}"))
        conn.commit()
        conn.close()
        Store(db).close()  # each open fixes the case again
    assert list(tmp_path.glob("n.db.pre-migration-*")) == schema_copies
    casefix = list(tmp_path.glob("n.db.pre-casefix-*"))
    assert len(casefix) <= 1, f"at most one casefix copy: {casefix}"


def test_doctor_corrupt_database_no_traceback(tmp_path):
    # G2: a corrupt collection is operational truth, not a traceback
    import subprocess
    import sys
    db = tmp_path / "corrupt.db"
    db.write_bytes(b"this is not sqlite at all, just noise" * 100)
    import os
    env = dict(os.environ, NAMETAG_DB=str(db))
    proc = subprocess.run(
        [sys.executable, "-m", "nametag.server", "doctor"],
        capture_output=True, text=True, env=env, timeout=15,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert "Traceback" not in proc.stdout
