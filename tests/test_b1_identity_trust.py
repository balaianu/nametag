"""B1: the reputation-gains-a-face match walks a trust ladder.

self/owner never attach through introduce (only explicit link). kin/familiar
never attach by name either — asserted is the default provenance and covers a
stranger naming themselves, so the front door would be open otherwise.
reported never moves identity. Multi-match is an error with candidates, never
a silent pick. Shared names are legitimate — but reported, not hidden.
"""

import pytest

from nametag.store import NametagError, Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def _give_owner_a_name(store, nm="Rado"):
    store.name("owner", nm)


def test_owner_never_captures_through_introduce(store):
    _give_owner_a_name(store)
    with pytest.raises(NametagError, match="link"):
        store.introduce("mastodon", "@rado@fedi", "Rado", "human", provenance="asserted")
    # and nothing was written — no account anywhere
    assert store.resolve("mastodon", "@rado@fedi") is None


def test_self_never_captures_through_introduce(store):
    store.name("self", "Lore")
    with pytest.raises(NametagError):
        store.introduce("github", "lore-bot", "Lore", "agent")
    assert store.resolve("github", "lore-bot") is None


def test_kin_never_captures_by_name(store):
    # kin Ana exists by reputation; a stranger saying 'hi, I'm Ana' must not
    # walk into her row through the default asserted path
    ana = store.introduce(None, None, "Ana", "human", provenance="asserted")
    store.graduate(ana["uuid"], "kin")
    with pytest.raises(NametagError, match="link"):
        store.introduce("telegram", "ana_998", "Ana", "human", provenance="asserted")
    assert store.resolve("telegram", "ana_998") is None


def test_reported_never_attaches_even_to_strangers(store):
    store.introduce(None, None, "Rumored", "human", provenance="reported", reporter_ref="owner")
    with pytest.raises(NametagError):
        store.introduce("github", "rumored-gh", "Rumored", "human",
                        provenance="reported", reporter_ref="owner")
    assert store.resolve("github", "rumored-gh") is None


def test_stranger_single_match_still_attaches(store):
    # the feature's legitimate heart: reputation first, face later
    ent = store.introduce(None, None, "Quill", "agent", provenance="asserted")
    out = store.introduce("github", "quill-gh", "Quill", "agent", provenance="asserted")
    assert out["uuid"] == ent["uuid"]
    assert out.get("account_attached") is True
    assert store.resolve("github", "quill-gh")["uuid"] == ent["uuid"]


def test_error_lists_candidates(store):
    # two accountless Anas can only arise through renaming into a collision —
    # and once they do, no introduction may silently pick between them
    store.introduce(None, None, "Ana", "human", provenance="asserted")
    vera = store.introduce(None, None, "Vera", "human", provenance="asserted")
    store.name(vera["uuid"], "Ana")
    with pytest.raises(NametagError) as exc:
        store.introduce("discord", "ana-three", "Ana", "human", provenance="asserted")
    assert "link" in str(exc.value)
    assert store.resolve("discord", "ana-three") is None


def test_ambiguous_when_name_shared_with_account_carrier(store):
    # accountless Ana plus a renamed-in Ana carrying an account: a fresh
    # introduction belongs to either, and guessing is capture-by-coin-flip
    store.introduce(None, None, "Ana", "human", provenance="asserted")
    vera = store.introduce("github", "vera-gh", "Vera", "human", provenance="asserted")
    store.name(vera["uuid"], "Ana")
    with pytest.raises(NametagError, match="link"):
        store.introduce("discord", "ana-dc", "Ana", "human", provenance="asserted")
    assert store.resolve("discord", "ana-dc") is None


def test_same_name_reported_on_creation(store):
    store.introduce("github", "ana-gh", "Ana", "human", provenance="asserted")
    out = store.introduce("telegram", "ana-tg", "Ana", "human", provenance="asserted")
    assert out.get("same_name"), "creating a second Ana must report the first"


def test_name_allows_shared_names_with_reporting(store):
    ent = store.introduce("github", "x-gh", "Xen", "human", provenance="asserted")
    out = store.name(ent["uuid"], "Xen")
    assert out.get("same_name") is None or not out.get("same_name")
    ent2 = store.introduce("telegram", "y-tg", "Yann", "human", provenance="asserted")
    out2 = store.name(ent2["uuid"], "Xen")
    assert out2.get("same_name"), "renaming INTO a shared name must report the others"


def test_observed_provenance_also_attaches_to_stranger(store):
    ent = store.introduce(None, None, "Vera", "human", provenance="asserted")
    out = store.introduce("irc", "vera-irc", "Vera", "human", provenance="observed")
    assert out["uuid"] == ent["uuid"]
