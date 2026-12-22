"""R1-R3: redaction is structural, leaks close, entity provenance follows evidence."""

import json

import pytest

from nametag.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_one_char_forgetting_leaves_other_events_byte_identical(store):
    # the R1 repro shape: one-character name and id, another entity whose
    # name contains them as substrings
    alina = store.introduce("github", "alice-gh", "Alice", "human")
    store.note(alina["uuid"], "met Alice at 1pm")
    al = store.introduce("irc", "1", "Al", "human")
    before = {
        json.dumps(ev["payload"], sort_keys=True) for ev in store.events(limit=100)
    }
    store.forget_entity(al["uuid"])
    after = store.events(limit=100)
    for ev in after:
        blob = json.dumps(ev["payload"], sort_keys=True)
        if ev["type"] == "entity_forgotten":
            continue  # the act itself, new by design
        if "[forgotten]" in blob:
            continue  # Al's own events — redacted by design
        # every other event must be byte-identical to its pre-forgetting self
        assert blob in before, f"event mutated by redaction: {blob}"
    # and Alina's uuid survived everywhere
    assert any(alina["uuid"] in json.dumps(ev["payload"]) for ev in after)


def test_rejected_input_name_redacted(store):
    # a rejected differing name claim sits in input_name and must leave too
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    store.introduce("github", "v-gh", "VesnaTheImpaler", "human")
    store.forget_entity(ent["uuid"])
    blob = json.dumps([e["payload"] for e in store.events(limit=100)])
    assert "VesnaTheImpaler" not in blob


def test_unlinked_handle_redacted(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    store.link(ent["uuid"], "telegram", "v-secret-handle")
    store.unlink("telegram", "v-secret-handle")
    store.forget_entity(ent["uuid"])
    blob = json.dumps([e["payload"] for e in store.events(limit=100)])
    assert "v-secret-handle" not in blob


def test_entity_provenance_follows_new_observed_account(store):
    ent = store.introduce(None, None, "Rumor", "human",
                          provenance="reported", reporter_ref="owner")
    # rename sidesteps the face-match block: attach through link instead
    store.name(ent["uuid"], "RumorTwo")
    store.link(ent["uuid"], "github", "rumor-gh", provenance="observed")
    assert store.recall(ent["uuid"])["provenance"] == "observed"


def test_entity_provenance_follows_link(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human",
                          provenance="reported", reporter_ref="owner")
    store.link(ent["uuid"], "telegram", "v-tg", provenance="observed")
    rec = store.recall(ent["uuid"])
    assert rec["provenance"] == "observed"


def test_introduce_upgrade_reports_same_name(store):
    # R5: an observed blank tag upgraded by introduction can end up sharing
    # the owner's name — no capture, but the caller must be told
    store.name("owner", "Rado")
    store.observe("github", "r-gh")
    out = store.introduce("github", "r-gh", "Rado", "human")
    assert out.get("same_name"), "upgrade into a shared name must report it"
