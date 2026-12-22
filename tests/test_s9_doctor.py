"""S9/S10: doctor tells operational truth; schemas carry enums."""

import subprocess
import sys

import pytest

from nametag.store import Store


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "nametag" / "nametag.db"
    monkeypatch.setenv("NAMETAG_DB", str(path))
    s = Store(path)
    s.close()
    return path


def run_doctor(db_path):
    import os
    env = dict(os.environ, NAMETAG_DB=str(db_path))
    return subprocess.run(
        [sys.executable, "-m", "nametag.server", "doctor"],
        capture_output=True, text=True, env=env, timeout=15,
    )


def test_doctor_green_on_healthy_collection(db):
    proc = run_doctor(db)
    assert proc.returncode == 0
    assert "integrity" in proc.stdout
    assert "FAIL" not in proc.stdout


def test_doctor_fails_closed_on_missing(tmp_path):
    proc = run_doctor(tmp_path / "nothing.db")
    assert proc.returncode == 1


def test_doctor_flags_collision_forks(db):
    s = Store(db)
    a = s.introduce("github", "shared", "Aster", "human")
    b = s.introduce("telegram", "x", "Bryn", "human")
    s.conn.execute("UPDATE accounts SET platform = 'GitHub' WHERE nametag = ?", (a["uuid"],))
    s.conn.execute(
        "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
        " first_seen, last_seen) VALUES ('fk', ?, 'github', 'shared', 'observed',"
        " '2025-01-01', '2025-01-01')", (b["uuid"],))
    s.conn.commit()
    s.close()
    Store(db).close()  # reopen: migration journals the collision
    proc = run_doctor(db)
    assert proc.returncode == 1
    assert "fork" in proc.stdout


def test_schema_enums_render():
    import asyncio

    from nametag.server import mcp
    tools = asyncio.run(mcp.list_tools())
    by_name = {t.name: t for t in tools}
    prov = by_name["introduce"].input_schema["properties"]["provenance"]
    assert set(prov.get("enum", [])) == {"asserted", "observed", "reported"}
    rel = by_name["graduate"].input_schema["properties"]["relation"]
    assert "kin" in rel.get("enum", [])


def test_removal_verbs_annotated_destructive():
    import asyncio

    from nametag.server import mcp
    tools = asyncio.run(mcp.list_tools())
    by_name = {t.name: t for t in tools}
    for verb in ("unlink", "unrelate", "forget_note", "forget_entity"):
        ann = by_name[verb].annotations
        assert ann is not None and ann.destructive_hint is True, verb
