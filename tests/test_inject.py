import json
import os
import subprocess
import sys

import pytest

from nametag.inject import render_context, resolve_db_path, safe_name
from nametag.store import Store


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "nametag" / "nametag.db"
    monkeypatch.setenv("NAMETAG_DB", str(path))
    return path


def make_collection(path):
    store = Store(path)
    return store


# ---------------------------------------------------------------------------
# resolve_db_path
# ---------------------------------------------------------------------------


def test_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("NAMETAG_DB", str(tmp_path / "custom.db"))
    assert resolve_db_path() == tmp_path / "custom.db"


def test_default_when_no_override(monkeypatch):
    from nametag.store import default_db_path

    monkeypatch.delenv("NAMETAG_DB", raising=False)
    assert resolve_db_path() == default_db_path()


# ---------------------------------------------------------------------------
# silence cases: never inject noise, never raise
# ---------------------------------------------------------------------------


def test_missing_database_is_silence(db):
    assert render_context(db) is None


def test_unreadable_database_is_silence(db, tmp_path):
    db.parent.mkdir(parents=True)
    db.write_bytes(b"this is not a sqlite database at all")
    assert render_context(db) is None


def test_directory_where_file_expected_is_silence(db):
    db.mkdir(parents=True)
    assert render_context(db) is None


# ---------------------------------------------------------------------------
# identity rendering
# ---------------------------------------------------------------------------


def test_fresh_collection_renders_unnamed_self_and_owner(db):
    store = make_collection(db)
    store.close()
    out = render_context(db)
    assert "unnamed self (agent)" in out
    assert "owner is unnamed (human)" in out
    assert "no acquaintances yet" in out


def test_named_self_and_owner_render(db):
    store = make_collection(db)
    store.name("self", "Testbeing")
    store.name("owner", "Testowner")
    store.close()
    out = render_context(db)
    assert 'You are "Testbeing" (self, agent).' in out
    assert 'Your owner is "Testowner" (human).' in out


def test_census_orders_kin_first_then_familiar(db):
    store = make_collection(db)
    store.name("self", "T")
    zeta = store.introduce("telegram", "z1", "Zeta", "human")
    alpha = store.introduce("telegram", "a1", "Alpha", "human")
    store.graduate(zeta["uuid"], "familiar")
    store.graduate(alpha["uuid"], "kin")
    store.close()
    out = render_context(db)
    assert '"Alpha" (kin), "Zeta" (familiar)' in out


def test_census_overflow_degrades_to_count(db):
    store = make_collection(db)
    for i in range(10):
        ent = store.introduce("telegram", f"h{i}", f"Human{i:02d}", "human")
        store.graduate(ent["uuid"], "kin")
    store.close()
    out = render_context(db)
    assert "and 2 more of the circle" in out
    assert "10 acquaintances" in out


def test_unnamed_observed_counted_not_listed(db):
    store = make_collection(db)
    store.observe("telegram", "silent1")
    store.introduce("telegram", "named1", "Named", "human")
    store.close()
    out = render_context(db)
    assert '"Named"' not in out  # stranger names never render
    assert "1 named stranger" in out
    assert "plus 1 observed but unnamed" in out
    assert "2 acquaintances" in out


def test_singular_acquaintance_grammar(db):
    store = make_collection(db)
    store.introduce("telegram", "solo", "Solo", "human")
    store.close()
    out = render_context(db)
    assert "holds 1 acquaintance " in out


# ---------------------------------------------------------------------------
# sanitization at the render boundary
# ---------------------------------------------------------------------------


def test_control_characters_stripped_at_render(db):
    store = make_collection(db)
    # Bypass write-time validation to simulate a database written before it
    # existed — the render boundary is the last line of defense.
    store.conn.execute(
        "UPDATE nametags SET name = ? WHERE to_self = 'self'",
        ("evil\x00\x07name\nwith\nnewlines\x1b[31m",),
    )
    store.conn.commit()
    store.close()
    out = render_context(db)
    assert "\x00" not in out and "\x07" not in out and "\x1b" not in out
    assert "evilname with newlines" in out
    assert "\nwith\n" not in out.split("(self, agent)")[0]


def test_safe_name_caps_length():
    assert len(safe_name("x" * 200)) == 60


# ---------------------------------------------------------------------------
# end-to-end: the module as a hook system invokes it
# ---------------------------------------------------------------------------


def run_module(db_path, event="SessionStart"):
    env = dict(os.environ, NAMETAG_DB=str(db_path))
    return subprocess.run(
        [sys.executable, "-m", "nametag.inject", event],
        input="{}",
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )


def test_module_emits_hookspecific_output_shape(db):
    store = make_collection(db)
    store.name("self", "Testbeing")
    store.close()
    proc = run_module(db)
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    hook = payload["hookSpecificOutput"]
    assert hook["hookEventName"] == "SessionStart"
    assert 'You are "Testbeing"' in hook["additionalContext"]


def test_module_echoes_event_name(db):
    make_collection(db).close()
    proc = run_module(db, event="PostCompaction")
    assert json.loads(proc.stdout)["hookSpecificOutput"]["hookEventName"] == "PostCompaction"


def test_module_missing_db_exits_zero_with_empty_object(tmp_path):
    proc = run_module(tmp_path / "nothing" / "here.db")
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {}
