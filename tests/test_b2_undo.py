"""B2: deliberate removal. Wrong links, wrong edges, notes holding secrets,
and people asking to be forgotten are facts of a social memory's life —
a memory that cannot undo is a memory that cannot be corrected.
"""

import json

import pytest

from nametag.store import NametagError, Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def _setup(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human", provenance="asserted")
    return ent["uuid"]


# --- unlink ---

def test_unlink_removes_account(store):
    uuid = _setup(store)
    store.link(uuid, "telegram", "v-tg")
    out = store.unlink("telegram", "v-tg")
    assert out["unlinked"] is True
    assert store.resolve("telegram", "v-tg") is None


def test_unlink_by_account_uuid(store):
    uuid = _setup(store)
    acc_uuid = store.recall(uuid)["accounts"][0]["uuid"]
    out = store.unlink(account_uuid=acc_uuid)
    assert out["unlinked"] is True
    assert store.resolve("github", "v-gh") is None


def test_unlink_refuses_orphaning_unnamed(store):
    store.observe("irc", "anon-1")
    ent = store.resolve("irc", "anon-1")
    with pytest.raises(NametagError, match="forget_entity"):
        store.unlink("irc", "anon-1")
    # nothing removed
    assert store.resolve("irc", "anon-1") is not None


def test_unlink_allows_last_account_when_named(store):
    uuid = _setup(store)
    out = store.unlink("github", "v-gh")
    assert out["unlinked"] is True  # named entity stays findable by name
    assert store.recall(uuid)["name"] == "Vesna"


def test_unlink_journals_without_content(store):
    uuid = _setup(store)
    store.unlink("github", "v-gh")
    evts = store.events(type_="unlinked")
    assert len(evts) == 1
    assert "v-gh" not in json.dumps(evts[0]["payload"])


# --- unrelate ---

def test_unrelate_removes_edge(store):
    a = store.introduce("github", "a-gh", "Aster", "human")
    b = store.introduce("github", "b-gh", "Bryn", "human")
    edge = store.relate(a["uuid"], b["uuid"], "peer")
    out = store.unrelate(edge_uuid=edge["edge"])
    assert out["unrelated"] is True
    assert store.recall(a["uuid"])["edges"] == []


# --- forget_note ---

def test_forget_note_removes_text(store):
    uuid = _setup(store)
    n = store.note(uuid, "the secret is hunter2")
    store.forget_note(n["uuid"])
    rec = store.recall(uuid)
    assert rec["notes"] == []
    evts = store.events(type_="note_forgotten")
    assert len(evts) == 1
    assert "hunter2" not in json.dumps(evts[0]["payload"])


# --- forget_entity ---

def test_forget_entity_requires_uuid(store):
    uuid = _setup(store)
    with pytest.raises(NametagError):
        store.forget_entity("Vesna")  # names are not accepted — no way back


def test_forget_entity_cascades(store):
    uuid = _setup(store)
    store.note(uuid, "some note")
    other = store.introduce("github", "o-gh", "Otto", "human")
    store.relate(uuid, other["uuid"], "peer")
    store.forget_entity(uuid)
    with pytest.raises(NametagError):
        store.recall(uuid)
    # the peer edge is gone from the other side too
    assert store.recall(other["uuid"])["edges"] == []


def test_forget_entity_refuses_self_and_owner(store):
    for rel in ("self", "owner"):
        uuid = store.conn.execute(
            "SELECT uuid FROM nametags WHERE to_self = ?", (rel,)
        ).fetchone()["uuid"]
        with pytest.raises(NametagError):
            store.forget_entity(uuid)


def test_forget_entity_clears_dangling_reporters(store):
    source = store.introduce("github", "s-gh", "Source", "human")
    ent = store.introduce("github", "v-gh", "Vesna", "human",
                          provenance="reported", reporter_ref=source["uuid"])
    store.forget_entity(source["uuid"])
    rec = store.recall(ent["uuid"])
    assert rec["accounts"][0]["provenance"] == "reported"
    assert rec["accounts"][0]["reporter"] is None


def test_forget_entity_redacts_journal(store):
    uuid = _setup(store)
    store.link(uuid, "telegram", "v-tg-secret-handle")
    store.name(uuid, "VesnaRenamed")
    store.forget_entity(uuid)
    for ev in store.events(limit=100):
        blob = json.dumps(ev["payload"])
        assert "Vesna" not in blob, f"name survived in {ev['type']}"
        assert "VesnaRenamed" not in blob
        assert "v-tg-secret-handle" not in blob
        assert "v-gh" not in blob
    # but the journal itself survives: types and times intact
    types = [e["type"] for e in store.events(limit=100)]
    assert "introduced" in types


def test_forget_entity_journals_the_act_without_content(store):
    uuid = _setup(store)
    store.forget_entity(uuid)
    evts = store.events(type_="entity_forgotten")
    assert len(evts) == 1
    assert evts[0]["payload"]["entity"] == uuid
    assert "Vesna" not in json.dumps(evts[0]["payload"])
