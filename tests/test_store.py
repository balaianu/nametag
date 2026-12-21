import sqlite3

import pytest

from nametag.store import NametagError, Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


# ---------------------------------------------------------------------------
# bootstrap and schema invariants
# ---------------------------------------------------------------------------


def test_bootstrap_creates_exactly_self_and_owner(store):
    rows = store.conn.execute("SELECT to_self FROM nametags").fetchall()
    assert sorted(r["to_self"] for r in rows) == ["owner", "self"]


def test_self_is_agent_owner_is_human(store):
    rows = {
        r["to_self"]: r["kind"]
        for r in store.conn.execute("SELECT to_self, kind FROM nametags WHERE to_self IS NOT NULL")
    }
    assert rows["self"] == "agent"
    assert rows["owner"] == "human"


def test_second_owner_rejected_by_schema(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO nametags (uuid, kind, to_self, created_at)"
            " VALUES ('x', 'human', 'owner', 'now')"
        )


def test_second_self_rejected_by_schema(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO nametags (uuid, kind, to_self, created_at)"
            " VALUES ('x', 'agent', 'self', 'now')"
        )


def test_blank_slate_means_no_other_rows(store):
    assert store.conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"] == 0
    assert store.conn.execute("SELECT COUNT(*) c FROM edges").fetchone()["c"] == 0


def test_vocabulary_seeded(store):
    keys = {
        r["key"] for r in store.conn.execute("SELECT key FROM relation_types").fetchall()
    }
    assert {"kin", "familiar", "owns", "serves", "peer", "co_present"} <= keys
    assert "stranger" not in keys  # stranger is the null state, never stored


def test_reopen_is_idempotent(tmp_path):
    db = tmp_path / "test.db"
    Store(db).close()
    s = Store(db)
    rows = s.conn.execute("SELECT to_self FROM nametags").fetchall()
    assert len(rows) == 2
    s.close()


# ---------------------------------------------------------------------------
# observe
# ---------------------------------------------------------------------------


def test_observe_creates_blank_tag(store):
    out = store.observe("telegram", "12345")
    assert out["created"] is True
    assert out["relation"] == "stranger"
    assert out["kind"] == "unknown"
    assert out["name"] is None


def test_observe_repeat_thickens_not_duplicates(store):
    first = store.observe("telegram", "12345")
    second = store.observe("telegram", "12345")
    assert second["created"] is False
    assert second["uuid"] == first["uuid"]
    count = store.conn.execute("SELECT COUNT(*) c FROM nametags").fetchone()["c"]
    assert count == 3  # self, owner, one observed


def test_observe_first_seen_stable_last_seen_bumps(store):
    store.observe("telegram", "12345")
    acc1 = store.conn.execute(
        "SELECT first_seen, last_seen FROM accounts WHERE platform_id = '12345'"
    ).fetchone()
    store.observe("telegram", "12345")
    acc2 = store.conn.execute(
        "SELECT first_seen, last_seen FROM accounts WHERE platform_id = '12345'"
    ).fetchone()
    assert acc1["first_seen"] == acc2["first_seen"]
    assert acc2["last_seen"] >= acc1["last_seen"]


def test_observe_context_becomes_first_note(store):
    store.observe("telegram", "12345", context="community chat, answered a question")
    out = store.observe("telegram", "12345")
    notes = store.conn.execute(
        "SELECT text FROM notes WHERE nametag = ?", (out["uuid"],)
    ).fetchall()
    assert len(notes) == 1
    assert "community chat" in notes[0]["text"]


def test_observe_rejects_bad_kind(store):
    with pytest.raises(NametagError):
        store.observe("telegram", "12345", kind="cyborg")


# ---------------------------------------------------------------------------
# resolve / recall / lookup / list
# ---------------------------------------------------------------------------


def test_resolve_hit_and_miss(store):
    store.observe("telegram", "12345")
    hit = store.resolve("telegram", "12345")
    assert hit is not None
    assert hit["relation"] == "stranger"
    assert hit["account"]["provenance"] == "observed"
    assert store.resolve("telegram", "99999") is None
    assert store.resolve("discord", "12345") is None


def test_recall_full_tag(store):
    store.introduce("telegram", "12345", "Ada", "human")
    store.note("Ada", "prefers concise answers")
    store.link("Ada", "github", "ada-lovelace")
    tag = store.recall("Ada")
    assert tag["name"] == "Ada"
    assert tag["kind"] == "human"
    assert len(tag["accounts"]) == 2
    assert any(a["platform"] == "github" for a in tag["accounts"])
    assert tag["notes"][0]["text"] == "prefers concise answers"


def test_find_by_uuid_and_by_name(store):
    e = store.introduce("telegram", "12345", "Ada", "human")
    assert store.recall(e["uuid"])["name"] == "Ada"
    assert store.recall("ada")["name"] == "Ada"  # case-insensitive


def test_ambiguous_name_is_error_not_coin_flip(store):
    store.introduce("telegram", "1", "Sam", "human")
    store.introduce("telegram", "2", "Sam", "human")
    with pytest.raises(NametagError, match="uuid"):
        store.recall("Sam")


def test_missing_reference_is_error(store):
    with pytest.raises(NametagError):
        store.recall("nobody-here")


def test_lookup_fuzzy(store):
    store.introduce("telegram", "ada_tg", "Ada", "human")
    store.observe("discord", "lovelace_fan")
    hits = store.lookup("ada")
    names = {h["name"] for h in hits}
    assert "Ada" in names
    hits = store.lookup("lovelace")
    assert len(hits) == 1  # matches via account handle, entity has no name yet


def test_list_filters(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "Clyde", "bot")
    store.graduate("Ada", "familiar")
    familiars = store.list_entities(relation="familiar")
    assert len(familiars) == 1 and familiars[0]["name"] == "Ada"
    bots = store.list_entities(kind="bot")
    assert len(bots) == 1 and bots[0]["name"] == "Clyde"
    strangers = store.list_entities(relation="stranger")
    assert {s["name"] for s in strangers} == {"Clyde"}


def test_list_includes_self_and_owner_unfiltered(store):
    rows = store.list_entities()
    relations = {r["relation"] for r in rows}
    assert "self" in relations and "owner" in relations


# ---------------------------------------------------------------------------
# introduce / link
# ---------------------------------------------------------------------------


def test_introduce_accountless_reputation_entry(store):
    e = store.introduce(None, None, "Liviu", "human", provenance="reported")
    assert e["accountless"] is True
    row = store.recall(e["uuid"])
    assert row["name"] == "Liviu"
    assert row["accounts"] == []


def test_introduce_accountless_duplicate_name_refused(store):
    store.introduce(None, None, "Liviu", "human", provenance="reported")
    with pytest.raises(NametagError, match="already exists"):
        store.introduce(None, None, "Liviu", "human", provenance="reported")


def test_introduce_accountless_duplicate_even_when_named_entity_has_accounts(store):
    store.introduce("telegram", "1", "Sam", "human")
    with pytest.raises(NametagError, match="already exists"):
        store.introduce(None, None, "Sam", "human", provenance="reported")


def test_introduce_half_account_is_error(store):
    with pytest.raises(NametagError, match="together"):
        store.introduce("telegram", None, "Liviu", "human")
    with pytest.raises(NametagError, match="together"):
        store.introduce(None, "123", "Liviu", "human")


def test_accountless_entity_accepts_account_later_via_link(store):
    e = store.introduce(None, None, "Liviu", "human", provenance="reported")
    store.link(e["uuid"], "telegram", "liviu_tg", provenance="asserted")
    row = store.recall("Liviu")
    assert len(row["accounts"]) == 1
    assert row["accounts"][0]["platform_id"] == "liviu_tg"
    # and resolve now finds the same entity — reputation reconciled with sighting
    hit = store.resolve("telegram", "liviu_tg")
    assert hit["uuid"] == e["uuid"]


def test_introduce_creates_asserted_entity(store):
    out = store.introduce("telegram", "12345", "Ada", "human")
    assert out["name"] == "Ada"
    assert out["upgraded"] is False
    acc = store.conn.execute(
        "SELECT provenance FROM accounts WHERE platform_id = '12345'"
    ).fetchone()
    assert acc["provenance"] == "asserted"


def test_introduce_upgrades_blank_tag_in_place(store):
    blank = store.observe("telegram", "12345")
    out = store.introduce("telegram", "12345", "Ada", "human")
    assert out["upgraded"] is True
    assert out["uuid"] == blank["uuid"]  # same entity, not a duplicate
    count = store.conn.execute("SELECT COUNT(*) c FROM nametags").fetchone()["c"]
    assert count == 3


def test_introduce_never_erases_existing_name(store):
    store.introduce("telegram", "1", "Ada", "human")
    out = store.introduce("telegram", "1", "Adaeze", "human")
    assert out["name"] == "Ada"  # first introduction stands; names change via name()


def test_link_adds_account(store):
    store.introduce("telegram", "1", "Ada", "human")
    out = store.link("Ada", "github", "ada-gh")
    assert out["linked"] is True
    assert len(store.recall("Ada")["accounts"]) == 2


def test_link_conflict_reported_never_rewritten(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "Bob", "human")
    store.link("Ada", "github", "shared-handle")
    with pytest.raises(NametagError, match="merge"):
        store.link("Bob", "github", "shared-handle")


def test_link_same_entity_is_noop(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.link("Ada", "github", "ada-gh")
    out = store.link("Ada", "github", "ada-gh")
    assert out["linked"] is False and out["already_known"] is True


# ---------------------------------------------------------------------------
# name
# ---------------------------------------------------------------------------


def test_name_christens_and_events(store):
    store.observe("telegram", "1")
    e = store.resolve("telegram", "1")
    out = store.name(e["uuid"], "the quiet one")
    assert out["changed"] is True and out["previous"] is None
    ev = store.conn.execute(
        "SELECT type, payload FROM events WHERE type = 'named'"
    ).fetchone()
    assert ev is not None
    assert "the quiet one" in ev["payload"]


def test_rename_keeps_lineage(store):
    store.introduce("telegram", "1", "Ada", "human")
    out = store.name("Ada", "Countess")
    assert out["previous"] == "Ada"
    assert store.recall("Countess")["name"] == "Countess"


# ---------------------------------------------------------------------------
# graduate
# ---------------------------------------------------------------------------


def test_graduate_writes_event(store):
    store.introduce("telegram", "1", "Ada", "human")
    out = store.graduate("Ada", "familiar")
    assert out["changed"] is True and out["previous"] == "stranger"
    ev = store.conn.execute(
        "SELECT payload FROM events WHERE type = 'relation_changed'"
    ).fetchone()
    assert '"stranger"' in ev["payload"] and '"familiar"' in ev["payload"]


def test_graduate_back_to_stranger_is_null(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.graduate("Ada", "familiar")
    store.graduate("Ada", "stranger")
    row = store.conn.execute(
        "SELECT to_self FROM nametags WHERE name = 'Ada'"
    ).fetchone()
    assert row["to_self"] is None  # stranger is never stored


def test_graduate_rejects_self_and_owner_rows(store):
    with pytest.raises(NametagError):
        store.graduate(store.self_uuid(), "kin")
    owner = store.conn.execute(
        "SELECT uuid FROM nametags WHERE to_self = 'owner'"
    ).fetchone()["uuid"]
    with pytest.raises(NametagError):
        store.graduate(owner, "familiar")


def test_graduate_rejects_self_owner_as_targets(store):
    store.introduce("telegram", "1", "Ada", "human")
    with pytest.raises(NametagError):
        store.graduate("Ada", "owner")
    with pytest.raises(NametagError):
        store.graduate("Ada", "self")


def test_graduate_idempotent(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.graduate("Ada", "kin")
    out = store.graduate("Ada", "kin")
    assert out["changed"] is False


# ---------------------------------------------------------------------------
# relate
# ---------------------------------------------------------------------------


def test_relate_edge_roundtrip(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "k9", "bot")
    out = store.relate("Ada", "k9", "owns")
    assert out["created"] is True
    tag = store.recall("k9")
    assert tag["edges"][0]["type"] == "owns"
    assert tag["edges"][0]["direction"] == "incoming"
    assert tag["edges"][0]["other"]["name"] == "Ada"


def test_relate_repeat_thickens(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "k9", "bot")
    store.relate("Ada", "k9", "owns")
    second = store.relate("Ada", "k9", "owns")
    assert second["created"] is False
    count = store.conn.execute("SELECT COUNT(*) c FROM edges").fetchone()["c"]
    assert count == 1


def test_relate_rejects_self_relations(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "Bob", "human")
    with pytest.raises(NametagError, match="graduate"):
        store.relate("Ada", "Bob", "familiar")


def test_relate_rejects_unknown_type(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "Bob", "human")
    with pytest.raises(NametagError):
        store.relate("Ada", "Bob", "worships")


def test_relate_self_edge_rejected(store):
    store.introduce("telegram", "1", "Ada", "human")
    with pytest.raises(NametagError):
        store.relate("Ada", "Ada", "friend")


def test_relate_reported_requires_reporter(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "Bob", "human")
    with pytest.raises(NametagError, match="reporter"):
        store.relate("Ada", "Bob", "friend", provenance="reported")
    store.introduce("telegram", "3", "Carol", "human")
    out = store.relate("Ada", "Bob", "friend", provenance="reported", reporter_ref="Carol")
    assert out["created"] is True


def test_relate_kin_is_valid_edge(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.introduce("telegram", "2", "Bob", "human")
    out = store.relate("Ada", "Bob", "kin")  # kin is valid_for both
    assert out["created"] is True


# ---------------------------------------------------------------------------
# retrieval refinement: self/owner literals, note search, events read
# ---------------------------------------------------------------------------


def test_find_accepts_self_and_owner_literals(store):
    assert store.recall("self")["relation"] == "self"
    assert store.recall("owner")["relation"] == "owner"
    store.name("self", "TestBeing")
    assert store.recall("self")["name"] == "TestBeing"


def test_lookup_matches_note_content_with_excerpt(store):
    e = store.introduce("github", "mgaitan", "Martín", "human")
    store.note(e["uuid"], "The maintainer in Córdoba, Argentina, whose bot shaped everything.")
    hits = store.lookup("Córdoba")
    assert len(hits) == 1
    assert hits[0]["name"] == "Martín"
    assert "note_excerpt" in hits[0]
    assert "Córdoba" in hits[0]["note_excerpt"]


def test_lookup_direct_match_carries_no_excerpt(store):
    store.introduce("github", "mgaitan", "Martín", "human")
    hits = store.lookup("Martín")
    assert "note_excerpt" not in hits[0]


def test_events_read_journal_newest_first(store):
    store.introduce("telegram", "1", "Ada", "human")
    store.name("Ada", "Ada Lovelace")
    rows = store.events()
    types = [r["type"] for r in rows]
    assert types[0] == "named"
    assert "introduced" in types
    assert rows[0]["payload"]["name"] == "Ada Lovelace"
    filtered = store.events(type_="named")
    assert len(filtered) == 1
