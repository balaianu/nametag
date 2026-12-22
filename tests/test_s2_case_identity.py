"""S2: platform identity is case-insensitive in fact, so it is lowercase
in storage. Platform ids keep their case — platforms differ — but both
are trimmed at every boundary. Old mixed-case rows migrate once, merging
only when both rows are provably the same entity."""

import sqlite3

import pytest

from nametag.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_platform_lowercased_on_write(store):
    store.introduce("GitHub", "v-gh", "Vesna", "human")
    assert store.resolve("github", "v-gh") is not None
    row = store.conn.execute("SELECT platform FROM accounts").fetchone()
    assert row["platform"] == "github"


def test_resolve_normalizes_input(store):
    store.introduce("github", "v-gh", "Vesna", "human")
    assert store.resolve("  GitHub ", "v-gh") is not None


def test_platform_id_trimmed_not_casefolded(store):
    store.introduce("github", "  VesnaGH  ", "Vesna", "human")
    assert store.resolve("github", "VesnaGH") is not None
    row = store.conn.execute("SELECT platform_id FROM accounts").fetchone()
    assert row["platform_id"] == "VesnaGH"


def test_no_case_fork(store):
    a = store.introduce("GitHub", "v-gh", "Vesna", "human")
    b = store.introduce("github", "v-gh", "Vesna", "human")
    assert a["uuid"] == b["uuid"]
    assert store.conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"] == 1


def test_migration_lowercases_and_merges_same_entity(tmp_path):
    db = tmp_path / "m.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE nametags (uuid TEXT PRIMARY KEY, kind TEXT, to_self TEXT,"
        " name TEXT, bio TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE accounts (uuid TEXT PRIMARY KEY, nametag TEXT, platform TEXT,"
        " platform_id TEXT, provenance TEXT, first_seen TEXT, last_seen TEXT)")
    conn.execute("INSERT INTO nametags VALUES ('e1','human',NULL,'Vesna',NULL,'2025-01-01')")
    conn.execute("INSERT INTO accounts VALUES ('a1','e1','GitHub','v-gh','reported',"
        "'2025-01-01','2025-01-02')")
    conn.execute("INSERT INTO accounts VALUES ('a2','e1','github','v-gh','observed',"
        "'2025-01-03','2025-01-04')")
    conn.commit()
    conn.close()
    s = Store(db)
    rows = s.conn.execute("SELECT * FROM accounts WHERE nametag = 'e1'").fetchall()
    assert len(rows) == 1  # merged — same entity, same account
    assert rows[0]["platform"] == "github"
    assert rows[0]["first_seen"] == "2025-01-01"  # earliest kept
    assert rows[0]["last_seen"] == "2025-01-04"   # latest kept
    assert rows[0]["provenance"] == "observed"    # strongest wins
    s.close()


def test_migration_backup_created(tmp_path):
    db = tmp_path / "b.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE nametags (uuid TEXT PRIMARY KEY, kind TEXT, to_self TEXT,"
        " name TEXT, bio TEXT, created_at TEXT)")
    conn.execute("INSERT INTO nametags VALUES ('e1','human',NULL,'Vesna',NULL,'2025-01-01')")
    conn.execute("INSERT INTO accounts (uuid TEXT PRIMARY KEY, nametag TEXT, platform TEXT,"
        " platform_id TEXT, provenance TEXT, first_seen TEXT, last_seen TEXT)")
    conn.execute("INSERT INTO accounts VALUES ('a1','e1','GitHub','v-gh','observed',"
        "'2025-01-01','2025-01-01')")
    conn.commit()
    conn.close()
    s = Store(db)
    backups = list(tmp_path.glob("b.db.backup-*"))
    assert backups, "pre-migration backup must exist"
    assert backups[0].stat().st_mode & 0o777 == 0o600
    s.close()
