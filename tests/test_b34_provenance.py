"""B3/B4: provenance strengthens everywhere, and the chain of custody shows.

Provenance only ever strengthens — but v0.3.2 applied that rule solely in
introduce, so hearsay stayed hearsay even after the being witnessed the
account itself. And recall hid the reporter, so a rumor read as fact.
"""

import pytest

from nametag.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_observe_strengthens_reported_account(store):
    store.introduce("github", "v-gh", "Vesna", "human",
                    provenance="reported", reporter_ref="owner")
    store.observe("github", "v-gh")
    acc = store.resolve("github", "v-gh")
    assert acc["account"]["provenance"] == "observed"


def test_observe_strengthening_journals_old_value(store):
    store.introduce("github", "v-gh", "Vesna", "human",
                    provenance="reported", reporter_ref="owner")
    store.observe("github", "v-gh")
    evts = store.events(type_="provenance_strengthened")
    assert len(evts) >= 1
    assert evts[0]["payload"].get("from") == "reported"
    assert evts[0]["payload"].get("to") == "observed"


def test_link_already_known_strengthens(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human",
                          provenance="reported", reporter_ref="owner")
    store.link(ent["uuid"], "github", "v-gh", provenance="observed")
    acc = store.resolve("github", "v-gh")
    assert acc["account"]["provenance"] == "observed"


def test_relate_observed_strengthens_reported_edge(store):
    a = store.introduce("github", "a-gh", "Aster", "human", provenance="asserted")
    b = store.introduce("github", "b-gh", "Bryn", "human", provenance="asserted")
    store.relate(a["uuid"], b["uuid"], "peer", provenance="reported", reporter_ref="owner")
    store.relate(a["uuid"], b["uuid"], "peer", provenance="observed")
    rec = store.recall(a["uuid"])
    edge = [e for e in rec["edges"] if e["type"] == "peer"][0]
    assert edge["provenance"] == "observed"


def test_never_weakens(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human",
                          provenance="asserted")
    store.link(ent["uuid"], "github", "v-gh", provenance="reported", reporter_ref="owner")
    acc = store.resolve("github", "v-gh")
    assert acc["account"]["provenance"] == "asserted"


def test_recall_exposes_account_reporter(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human",
                          provenance="reported", reporter_ref="owner")
    rec = store.recall(ent["uuid"])
    assert "reporter" in rec["accounts"][0]


def test_recall_exposes_edge_reporter(store):
    a = store.introduce("github", "a-gh", "Aster", "human", provenance="asserted")
    b = store.introduce("github", "b-gh", "Bryn", "human", provenance="asserted")
    store.relate(a["uuid"], b["uuid"], "peer", provenance="reported", reporter_ref="owner")
    rec = store.recall(a["uuid"])
    assert "reporter" in rec["edges"][0]


def test_accountless_entity_carries_provenance(store):
    ent = store.introduce(None, None, "Rumor", "human",
                          provenance="reported", reporter_ref="owner")
    rec = store.recall(ent["uuid"])
    assert rec.get("provenance") == "reported"
    assert "reporter" in rec


def test_recall_returns_note_edge_account_uuids(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human", provenance="asserted")
    store.note(ent["uuid"], "first met at the conference")
    rec = store.recall(ent["uuid"])
    assert rec["notes"][0].get("uuid")
    assert rec["accounts"][0].get("uuid")


def test_strengthening_clears_reporter_for_observed(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human",
                          provenance="reported", reporter_ref="owner")
    store.observe("github", "v-gh")
    rec = store.recall(ent["uuid"])
    # witnessed first-hand: the hearsay chain no longer applies
    assert rec["accounts"][0]["reporter"] is None


def test_backfill_migration_fills_entity_provenance(tmp_path):
    # simulate a pre-migration database: nametags without provenance columns
    import json
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE nametags (uuid TEXT PRIMARY KEY, kind TEXT, to_self TEXT,"
        " name TEXT, bio TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE events (uuid TEXT, type TEXT, payload TEXT, created_at TEXT)")
    conn.execute("INSERT INTO nametags VALUES ('e1','human',NULL,'Rumor',NULL,'2025-01-01')")
    conn.execute("INSERT INTO nametags VALUES ('owner-uuid','human','owner',"
        "'Owner',NULL,'2025-01-01')")
    conn.execute("INSERT INTO events VALUES ('ev1','introduced',?, '2025-01-01')",
                 (json.dumps({"entity": "e1", "provenance": "reported",
                              "reporter": "owner-uuid"}),))
    conn.commit()
    conn.close()
    # opening with new code must not crash and must backfill
    s = Store(db)
    row = s.conn.execute("SELECT * FROM nametags WHERE uuid = 'e1'").fetchone()
    assert row["provenance"] == "reported"
    assert row["reporter"] == "owner-uuid"
    s.close()
