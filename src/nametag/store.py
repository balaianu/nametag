"""Nametag storage layer.

SQLite-backed, single-process. All verb logic lives here as plain functions so
it can be tested without the MCP transport. The server layer is a thin wrapper.

Design notes:
- `to_self` is a column on the entity row, not an edge: the singleton perspective
  is hot-path and carries the uniqueness invariants (exactly one self, one owner).
- stranger is never stored. Null `to_self` IS stranger.
- provenance (asserted / observed / reported) is on both accounts and edges,
  because both are claims about the world that can be right or wrong.
- Everything is double-timestamped where recurrence is evidence: first_seen is
  the first time the being noticed, last_seen the most recent confirmation.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid as uuidlib
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("human", "agent", "bot", "service", "unknown")
PROVENANCES = ("asserted", "observed", "reported")

# The controlled vocabulary. valid_for marks which population each type may be
# used in: 'self' (to_self column), 'edge' (edges table), or 'both'.
# stranger is deliberately absent: it is the null state, never a stored value.
RELATION_TYPES = {
    "self": "self",
    "owner": "self",
    "kin": "both",
    "familiar": "self",
    "friend": "both",
    "owns": "edge",
    "serves": "edge",
    "peer": "edge",
    "co_present": "edge",
}

GRADUATABLE = ("kin", "familiar", "stranger")  # self/owner are never graduation targets

SCHEMA = """
CREATE TABLE IF NOT EXISTS nametags (
    uuid TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('human', 'agent', 'bot', 'service', 'unknown')),
    to_self TEXT CHECK (to_self IN ('self', 'owner', 'kin', 'familiar')),
    name TEXT,
    bio TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_self ON nametags(to_self) WHERE to_self = 'self';
CREATE UNIQUE INDEX IF NOT EXISTS one_owner ON nametags(to_self) WHERE to_self = 'owner';

CREATE TABLE IF NOT EXISTS accounts (
    uuid TEXT PRIMARY KEY,
    nametag TEXT NOT NULL REFERENCES nametags(uuid),
    platform TEXT NOT NULL,
    platform_id TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('asserted', 'observed', 'reported')),
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE (platform, platform_id)
);
CREATE INDEX IF NOT EXISTS accounts_nametag ON accounts(nametag);

CREATE TABLE IF NOT EXISTS relation_types (
    key TEXT PRIMARY KEY,
    valid_for TEXT NOT NULL CHECK (valid_for IN ('self', 'edge', 'both'))
);

CREATE TABLE IF NOT EXISTS edges (
    uuid TEXT PRIMARY KEY,
    subject TEXT NOT NULL REFERENCES nametags(uuid),
    object TEXT NOT NULL REFERENCES nametags(uuid),
    type TEXT NOT NULL REFERENCES relation_types(key),
    provenance TEXT NOT NULL CHECK (provenance IN ('asserted', 'observed', 'reported')),
    reporter TEXT REFERENCES nametags(uuid),
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE (subject, object, type)
);
CREATE INDEX IF NOT EXISTS edges_subject ON edges(subject);
CREATE INDEX IF NOT EXISTS edges_object ON edges(object);

CREATE TABLE IF NOT EXISTS notes (
    uuid TEXT PRIMARY KEY,
    nametag TEXT NOT NULL REFERENCES nametags(uuid),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_nametag ON notes(nametag);

CREATE TABLE IF NOT EXISTS events (
    uuid TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def default_db_path() -> Path:
    """Conventional XDG location for the collection database."""
    import os

    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "nametag" / "nametag.db"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _uuid() -> str:
    return str(uuidlib.uuid4())


class NametagError(Exception):
    """Expected, recoverable failure: bad reference, vocabulary violation,
    conflicting claim. The caller can read the message and correct course."""


def _locked(fn):
    """Serialize public store operations. The connection is shared across MCP
    worker threads; an RLock is sufficient because verbs compose (introduce may
    call _find, which reads) and the store is single-process by design."""

    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


class Store:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False because MCP servers run tool calls on worker
        # threads; the lock below serializes all access, which is correct for a
        # single-process store and cheap at this scale.
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._seed_vocabulary()
        self._bootstrap()
        self.conn.commit()

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------------
    # bootstrap and vocabulary
    # ------------------------------------------------------------------

    def _seed_vocabulary(self):
        for key, valid_for in RELATION_TYPES.items():
            self.conn.execute(
                "INSERT OR IGNORE INTO relation_types (key, valid_for) VALUES (?, ?)",
                (key, valid_for),
            )

    def _bootstrap(self):
        """A blank-slate collection still has exactly two rows: the being and
        its owner. Everything else is earned."""
        now = _now()
        for to_self, kind in (("self", "agent"), ("owner", "human")):
            exists = self.conn.execute(
                "SELECT uuid FROM nametags WHERE to_self = ?", (to_self,)
            ).fetchone()
            if not exists:
                self.conn.execute(
                    "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at)"
                    " VALUES (?, ?, ?, NULL, NULL, ?)",
                    (_uuid(), kind, to_self, now),
                )

    # ------------------------------------------------------------------
    # entity reference resolution
    # ------------------------------------------------------------------

    def _find(self, ref: str) -> sqlite3.Row:
        """Resolve a user-facing reference to a nametag row.

        Accepts the literals 'self' and 'owner' (unique by schema constraint,
        and the natural first reference any being tries), a uuid, or an exact
        display name (case-insensitive). Names are chosen, personal, and not
        guaranteed unique; ambiguity is an error, never a coin flip.
        """
        lowered = ref.lower()
        if lowered in ("self", "owner"):
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE to_self = ?", (lowered,)
            ).fetchone()
            if row:
                return row
            raise NametagError(f"no {lowered} row exists in this collection")
        row = self.conn.execute("SELECT * FROM nametags WHERE uuid = ?", (ref,)).fetchone()
        if row:
            return row
        rows = self.conn.execute(
            "SELECT * FROM nametags WHERE name IS NOT NULL AND lower(name) = lower(?)",
            (ref,),
        ).fetchall()
        if len(rows) == 1:
            return rows[0]
        if len(rows) > 1:
            raise NametagError(
                f"'{ref}' matches {len(rows)} entities by name; use the uuid instead"
            )
        raise NametagError(f"no entity found for '{ref}'")

    def _compact(self, row: sqlite3.Row) -> dict:
        return {
            "uuid": row["uuid"],
            "kind": row["kind"],
            "relation": row["to_self"] or "stranger",
            "name": row["name"],
        }

    def self_uuid(self) -> str:
        return self.conn.execute(
            "SELECT uuid FROM nametags WHERE to_self = 'self'"
        ).fetchone()["uuid"]

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------

    def _event(self, type_: str, payload: dict):
        self.conn.execute(
            "INSERT INTO events (uuid, type, payload, created_at) VALUES (?, ?, ?, ?)",
            (_uuid(), type_, json.dumps(payload), _now()),
        )

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------

    @_locked
    def resolve(self, platform: str, platform_id: str) -> dict | None:
        """Hot path: exact account token to entity. None on miss."""
        row = self.conn.execute(
            "SELECT a.uuid AS account_uuid, a.provenance, a.first_seen, a.last_seen,"
            "       n.* FROM accounts a JOIN nametags n ON n.uuid = a.nametag"
            " WHERE a.platform = ? AND a.platform_id = ?",
            (platform, platform_id),
        ).fetchone()
        if not row:
            return None
        out = self._compact(row)
        out["account"] = {
            "uuid": row["account_uuid"],
            "provenance": row["provenance"],
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
        }
        return out

    @_locked
    def recall(self, ref: str) -> dict:
        """The full tag: everything known about one entity."""
        row = self._find(ref)
        out = self._compact(row)
        out["bio"] = row["bio"]
        out["created_at"] = row["created_at"]
        out["accounts"] = [
            {
                "platform": a["platform"],
                "platform_id": a["platform_id"],
                "provenance": a["provenance"],
                "first_seen": a["first_seen"],
                "last_seen": a["last_seen"],
            }
            for a in self.conn.execute(
                "SELECT * FROM accounts WHERE nametag = ? ORDER BY first_seen", (row["uuid"],)
            )
        ]
        out["notes"] = [
            {"text": n["text"], "created_at": n["created_at"]}
            for n in self.conn.execute(
                "SELECT * FROM notes WHERE nametag = ? ORDER BY created_at", (row["uuid"],)
            )
        ]
        edges = []
        for e in self.conn.execute(
            "SELECT * FROM edges WHERE subject = ? OR object = ? ORDER BY first_seen",
            (row["uuid"], row["uuid"]),
        ):
            other_uuid = e["object"] if e["subject"] == row["uuid"] else e["subject"]
            other = self.conn.execute(
                "SELECT uuid, name, kind FROM nametags WHERE uuid = ?", (other_uuid,)
            ).fetchone()
            edges.append(
                {
                    "type": e["type"],
                    "direction": "outgoing" if e["subject"] == row["uuid"] else "incoming",
                    "other": {"uuid": other["uuid"], "name": other["name"], "kind": other["kind"]},
                    "provenance": e["provenance"],
                    "first_seen": e["first_seen"],
                    "last_seen": e["last_seen"],
                }
            )
        out["edges"] = edges
        return out

    @_locked
    def lookup(self, text: str, limit: int = 10) -> list[dict]:
        """Fuzzy find by display name, account handle fragment, or note content.

        The note-content path exists because what survives in memory is often
        the substance rather than the name — 'the maintainer in Argentina',
        not 'Martin'. Entries matched only through notes carry a note_excerpt
        so the caller can judge the hit without a second round-trip."""
        like = f"%{text}%"
        rows = self.conn.execute(
            "SELECT DISTINCT n.* FROM nametags n"
            " LEFT JOIN accounts a ON a.nametag = n.uuid"
            " WHERE (n.name IS NOT NULL AND n.name LIKE ?) OR a.platform_id LIKE ?"
            " OR EXISTS (SELECT 1 FROM notes nt WHERE nt.nametag = n.uuid AND nt.text LIKE ?)"
            " ORDER BY n.created_at LIMIT ?",
            (like, like, like, limit),
        ).fetchall()
        out = []
        lowered = text.lower()
        for r in rows:
            entry = self._compact(r)
            direct = r["name"] is not None and lowered in r["name"].lower()
            if not direct:
                direct = self.conn.execute(
                    "SELECT 1 FROM accounts WHERE nametag = ? AND platform_id LIKE ? LIMIT 1",
                    (r["uuid"], like),
                ).fetchone() is not None
            if not direct:
                hit = self.conn.execute(
                    "SELECT text FROM notes WHERE nametag = ? AND text LIKE ?"
                    " ORDER BY created_at LIMIT 1",
                    (r["uuid"], like),
                ).fetchone()
                if hit:
                    excerpt = hit["text"]
                    if len(excerpt) > 140:
                        excerpt = excerpt[:140].rstrip() + "…"
                    entry["note_excerpt"] = excerpt
            out.append(entry)
        return out

    @_locked
    def list_entities(
        self,
        kind: str | None = None,
        relation: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Browse the collection, optionally filtered. Ordered by most recently seen."""
        clauses, params = [], []
        if kind is not None:
            if kind not in KINDS:
                raise NametagError(f"unknown kind '{kind}'; valid: {', '.join(KINDS)}")
            clauses.append("n.kind = ?")
            params.append(kind)
        if relation is not None:
            if relation == "stranger":
                clauses.append("n.to_self IS NULL")
            elif relation in ("self", "owner", "kin", "familiar"):
                clauses.append("n.to_self = ?")
                params.append(relation)
            else:
                raise NametagError(
                    f"unknown relation '{relation}'; valid: self, owner, kin, familiar, stranger"
                )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT n.*, MAX(a.last_seen) AS seen_last FROM nametags n"
            f" LEFT JOIN accounts a ON a.nametag = n.uuid"
            f" {where} GROUP BY n.uuid"
            f" ORDER BY seen_last DESC NULLS LAST, n.created_at DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [self._compact(r) for r in rows]

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------

    @_locked
    def events(
        self,
        limit: int = 20,
        since: str | None = None,
        type_: str | None = None,
    ) -> list[dict]:
        """Read the event log: what changed in the collection and when.

        Deliberate acts are journaled at write time; without a read path the
        journal is write-only and drift is invisible. Ordered newest first.
        """
        clauses, params = [], []
        if since is not None:
            clauses.append("created_at > ?")
            params.append(since)
        if type_ is not None:
            clauses.append("type = ?")
            params.append(type_)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            f"SELECT type, payload, created_at FROM events{where}"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [
            {
                "type": r["type"],
                "payload": json.loads(r["payload"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    @_locked
    def observe(
        self,
        platform: str,
        platform_id: str,
        kind: str | None = None,
        context: str | None = None,
    ) -> dict:
        """First attention. Creates a blank tag on first sighting, thickens on
        repeat. Always provenance=observed: the being witnessed this itself."""
        if kind is not None and kind not in KINDS:
            raise NametagError(f"unknown kind '{kind}'; valid: {', '.join(KINDS)}")
        now = _now()
        acc = self.conn.execute(
            "SELECT * FROM accounts WHERE platform = ? AND platform_id = ?",
            (platform, platform_id),
        ).fetchone()
        if acc:
            self.conn.execute(
                "UPDATE accounts SET last_seen = ? WHERE uuid = ?", (now, acc["uuid"])
            )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (acc["nametag"],)
            ).fetchone()
            out = self._compact(row)
            out["created"] = False
            return out
        entity_uuid = _uuid()
        self.conn.execute(
            "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at)"
            " VALUES (?, ?, NULL, NULL, NULL, ?)",
            (entity_uuid, kind or "unknown", now),
        )
        self.conn.execute(
            "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
            " first_seen, last_seen) VALUES (?, ?, ?, ?, 'observed', ?, ?)",
            (_uuid(), entity_uuid, platform, platform_id, now, now),
        )
        if context:
            self.conn.execute(
                "INSERT INTO notes (uuid, nametag, text, created_at) VALUES (?, ?, ?, ?)",
                (_uuid(), entity_uuid, f"first noticed: {context}", now),
            )
        self.conn.commit()
        row = self.conn.execute(
            "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
        ).fetchone()
        out = self._compact(row)
        out["created"] = True
        return out

    @_locked
    def note(self, ref: str, text: str) -> dict:
        """Diary write. Notes accumulate; they are never overwritten."""
        row = self._find(ref)
        note_uuid, now = _uuid(), _now()
        self.conn.execute(
            "INSERT INTO notes (uuid, nametag, text, created_at) VALUES (?, ?, ?, ?)",
            (note_uuid, row["uuid"], text, now),
        )
        self.conn.commit()
        return {"uuid": note_uuid, "entity": row["uuid"], "created_at": now}

    @_locked
    def name(self, ref: str, new_name: str) -> dict:
        """Christening. A display name is the being's to give and to change;
        the event log keeps the lineage."""
        row = self._find(ref)
        previous = row["name"]
        if previous == new_name:
            return {"entity": row["uuid"], "name": new_name, "changed": False}
        self.conn.execute(
            "UPDATE nametags SET name = ? WHERE uuid = ?", (new_name, row["uuid"])
        )
        self._event(
            "named", {"entity": row["uuid"], "name": new_name, "previous": previous}
        )
        self.conn.commit()
        return {"entity": row["uuid"], "name": new_name, "changed": True, "previous": previous}

    @_locked
    def introduce(
        self,
        platform: str | None,
        platform_id: str | None,
        name: str,
        kind: str,
        provenance: str = "asserted",
    ) -> dict:
        """Assertion-shaped creation: the entity presented itself or the owner
        pointed. If the account is already known from observation, the blank tag
        is upgraded in place rather than duplicated — the 'oh, THAT's who that
        was' moment.

        platform/platform_id may both be omitted: a report does not always
        carry an account token, and a being known only by reputation still
        enters the collection — hearsay is honest when labelled. The account
        attaches later through link. Accountless duplicates can never be
        told apart or merged, so an exact same-name entity existing already
        is an error, not a second row."""
        if kind not in KINDS:
            raise NametagError(f"unknown kind '{kind}'; valid: {', '.join(KINDS)}")
        if provenance not in PROVENANCES:
            raise NametagError(
                f"unknown provenance '{provenance}'; valid: {', '.join(PROVENANCES)}"
            )
        if (platform is None) != (platform_id is None):
            raise NametagError(
                "platform and platform_id must be given together or not at all"
            )
        now = _now()
        if platform is None:
            existing = self.conn.execute(
                "SELECT uuid FROM nametags WHERE name = ?", (name,)
            ).fetchone()
            if existing:
                raise NametagError(
                    f"an entity named '{name}' already exists ({existing['uuid']}); "
                    "accountless duplicates can never be told apart — use note, "
                    "or link when an account token surfaces"
                )
            entity_uuid = _uuid()
            self.conn.execute(
                "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at)"
                " VALUES (?, ?, NULL, ?, NULL, ?)",
                (entity_uuid, kind, name, now),
            )
            self._event(
                "introduced",
                {
                    "entity": entity_uuid,
                    "name": name,
                    "kind": kind,
                    "upgraded": False,
                    "accountless": True,
                    "provenance": provenance,
                },
            )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
            ).fetchone()
            out = self._compact(row)
            out["upgraded"] = False
            out["accountless"] = True
            return out
        acc = self.conn.execute(
            "SELECT * FROM accounts WHERE platform = ? AND platform_id = ?",
            (platform, platform_id),
        ).fetchone()
        if acc:
            entity_uuid = acc["nametag"]
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
            ).fetchone()
            # Upgrade what the introduction teaches; never silently erase.
            new_name = row["name"] or name
            new_kind = row["kind"] if row["kind"] != "unknown" else kind
            self.conn.execute(
                "UPDATE nametags SET name = ?, kind = ? WHERE uuid = ?",
                (new_name, new_kind, entity_uuid),
            )
            self.conn.execute(
                "UPDATE accounts SET last_seen = ?, provenance = ? WHERE uuid = ?",
                (now, provenance, acc["uuid"]),
            )
            self._event(
                "introduced",
                {"entity": entity_uuid, "name": name, "kind": kind, "upgraded": True},
            )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
            ).fetchone()
            out = self._compact(row)
            out["upgraded"] = True
            return out
        entity_uuid = _uuid()
        self.conn.execute(
            "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at)"
            " VALUES (?, ?, NULL, ?, NULL, ?)",
            (entity_uuid, kind, name, now),
        )
        self.conn.execute(
            "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
            " first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_uuid(), entity_uuid, platform, platform_id, provenance, now, now),
        )
        self._event(
            "introduced",
            {"entity": entity_uuid, "name": name, "kind": kind, "upgraded": False},
        )
        self.conn.commit()
        row = self.conn.execute(
            "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
        ).fetchone()
        out = self._compact(row)
        out["upgraded"] = False
        return out

    @_locked
    def link(
        self,
        ref: str,
        platform: str,
        platform_id: str,
        provenance: str = "observed",
    ) -> dict:
        """This account is also them. A conflicting existing link is the merge
        problem, which is deliberately out of scope: it is reported, never
        silently rewritten."""
        if provenance not in PROVENANCES:
            raise NametagError(
                f"unknown provenance '{provenance}'; valid: {', '.join(PROVENANCES)}"
            )
        row = self._find(ref)
        acc = self.conn.execute(
            "SELECT * FROM accounts WHERE platform = ? AND platform_id = ?",
            (platform, platform_id),
        ).fetchone()
        now = _now()
        if acc:
            if acc["nametag"] == row["uuid"]:
                self.conn.execute(
                    "UPDATE accounts SET last_seen = ? WHERE uuid = ?", (now, acc["uuid"])
                )
                self.conn.commit()
                return {"entity": row["uuid"], "linked": False, "already_known": True}
            raise NametagError(
                f"conflict: {platform}/{platform_id} is already linked to a different"
                f" entity ({acc['nametag']}). If both are the same being, that is a"
                " merge — deliberately not supported yet. Investigate before acting."
            )
        self.conn.execute(
            "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
            " first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_uuid(), row["uuid"], platform, platform_id, provenance, now, now),
        )
        self.conn.commit()
        return {"entity": row["uuid"], "linked": True}

    @_locked
    def graduate(self, ref: str, relation: str) -> dict:
        """The opinion act. Relations are stances, not measurements; this is
        always deliberate. self and owner are never graduation targets —
        ownership transfer is a different kind of act entirely."""
        if relation not in GRADUATABLE:
            raise NametagError(
                f"cannot graduate to '{relation}'; valid: {', '.join(GRADUATABLE)}"
                " (self and owner are not graduation targets)"
            )
        row = self._find(ref)
        if row["to_self"] in ("self", "owner"):
            raise NametagError(
                f"the {row['to_self']} row's relation cannot be changed by graduation"
            )
        previous = row["to_self"] or "stranger"
        target = None if relation == "stranger" else relation
        if previous == relation:
            return {"entity": row["uuid"], "relation": relation, "changed": False}
        self.conn.execute(
            "UPDATE nametags SET to_self = ? WHERE uuid = ?", (target, row["uuid"])
        )
        self._event(
            "relation_changed",
            {"entity": row["uuid"], "from": previous, "to": relation},
        )
        self.conn.commit()
        return {
            "entity": row["uuid"],
            "relation": relation,
            "changed": True,
            "previous": previous,
        }

    @_locked
    def relate(
        self,
        subject_ref: str,
        object_ref: str,
        type_: str,
        provenance: str = "observed",
        reporter_ref: str | None = None,
    ) -> dict:
        """Edge write: a typed relation between two entities. Validated against
        the controlled vocabulary; recurrence thickens rather than duplicates."""
        valid = RELATION_TYPES.get(type_)
        if valid is None:
            raise NametagError(
                f"unknown relation type '{type_}'; valid: {', '.join(RELATION_TYPES)}"
            )
        if valid == "self":
            raise NametagError(
                f"'{type_}' is a self-relation, not an edge type; use graduate instead"
            )
        if provenance not in PROVENANCES:
            raise NametagError(
                f"unknown provenance '{provenance}'; valid: {', '.join(PROVENANCES)}"
            )
        subject = self._find(subject_ref)
        obj = self._find(object_ref)
        if subject["uuid"] == obj["uuid"]:
            raise NametagError("self-edges carry no information")
        reporter_uuid = None
        if reporter_ref is not None:
            reporter_uuid = self._find(reporter_ref)["uuid"]
        elif provenance == "reported":
            raise NametagError("provenance=reported requires a reporter")
        now = _now()
        edge = self.conn.execute(
            "SELECT * FROM edges WHERE subject = ? AND object = ? AND type = ?",
            (subject["uuid"], obj["uuid"], type_),
        ).fetchone()
        if edge:
            self.conn.execute(
                "UPDATE edges SET last_seen = ? WHERE uuid = ?", (now, edge["uuid"])
            )
            self.conn.commit()
            return {"edge": edge["uuid"], "created": False}
        edge_uuid = _uuid()
        self.conn.execute(
            "INSERT INTO edges (uuid, subject, object, type, provenance, reporter,"
            " first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (edge_uuid, subject["uuid"], obj["uuid"], type_, provenance, reporter_uuid, now, now),
        )
        self.conn.commit()
        return {"edge": edge_uuid, "created": True}
