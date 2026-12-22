"""M1/M3: bio is writable; permissions tighten before content lands."""

import os
import stat

import pytest

from nametag.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


def test_describe_roundtrip(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    store.describe(ent["uuid"], "maintainer of the northern library")
    assert store.recall(ent["uuid"])["bio"] == "maintainer of the northern library"
    store.describe(ent["uuid"], None)
    assert store.recall(ent["uuid"])["bio"] is None


def test_describe_journaled_without_text(store):
    ent = store.introduce("github", "v-gh", "Vesna", "human")
    store.describe(ent["uuid"], "a private sketch")
    evts = store.events(type_="described")
    assert len(evts) == 1
    assert "private sketch" not in str(evts[0]["payload"])


@pytest.mark.skipif(os.name == "nt", reason="posix permissions")
def test_fresh_db_owner_only_from_first_write(tmp_path):
    path = tmp_path / "fresh.db"
    s = Store(path)
    s.close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
