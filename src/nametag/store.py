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
import os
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
    "friend": "edge",
    "owns": "edge",
    "serves": "edge",
    "peer": "edge",
    "co_present": "edge",
}

GRADUATABLE = ("kin", "familiar", "stranger")  # self/owner are never graduation targets

# Symmetric edge types are canonicalized at write time (subject/object ordered
# by uuid) so one symmetric fact is exactly one row. Directional types
# (owns, serves) keep their direction.
SYMMETRIC_EDGE_TYPES = {"kin", "friend", "peer", "co_present"}

# Epistemic strength ordering. Provenance only ever strengthens: direct
# witnessing outranks assertion, assertion outranks hearsay, and no verb may
# silently downgrade what a claim is worth.
PROVENANCE_STRENGTH = {"reported": 1, "asserted": 2, "observed": 3}

# Write-boundary validation. Names and ids are interpolated into future agent
# contexts by the injection hook, so control characters are stripped here at
# the chokepoint — defense at the source, not at every consumer. Length caps
# are generous but real: a name is not an essay, a note is not a novel, and
# unbounded content is a context-bomb vector as much as a storage concern.
MAX_NAME_LEN = 200
MAX_ID_LEN = 200
MAX_NOTE_LEN = 4000
MAX_RESULT_LIMIT = 1000

RESERVED_REFS = ("self", "owner")


def _strip_controls(value: str) -> str:
    """Remove control characters (including newlines and NULs) and collapse
    whitespace. What remains is safe to interpolate into a single line of
    structured context."""
    import unicodedata

    out = []
    for ch in value:
        cat = unicodedata.category(ch)
        if cat.startswith("C"):
            out.append(" " if ch in "\n\r\t" else "")
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _validated_name(value: str) -> str:
    """A display name must be single-line, non-empty, within the cap, and never
    one of the reserved reference literals — an entity named 'self' would be
    permanently shadowed by the bootstrap singleton it collides with."""
    cleaned = _strip_controls(value)
    if not cleaned:
        raise NametagError("a name cannot be empty or nothing but noise")
    if len(cleaned) > MAX_NAME_LEN:
        raise NametagError(f"name exceeds the {MAX_NAME_LEN}-character cap")
    if cleaned.lower() in RESERVED_REFS:
        raise NametagError(
            f"'{cleaned}' is a reserved reference literal; an entity so named"
            " would be unreachable by name forever"
        )
    return cleaned


def _validated_id(value: str, what: str) -> str:
    # Whitespace is never meaningful in an account token, only a typo — but
    # case IS meaningful in platform ids on some platforms, so folding stops
    # at trimming here. Platforms are brands and case carries no meaning in
    # them at all; they lowercase through their own helper below.
    cleaned = _strip_controls(value).strip()
    if not cleaned:
        raise NametagError(f"{what} cannot be empty")
    if len(cleaned) > MAX_ID_LEN:
        raise NametagError(f"{what} exceeds the {MAX_ID_LEN}-character cap")
    return cleaned


def _validated_platform(value: str) -> str:
    return _validated_id(value, "platform").lower()


def _norm_platform_read(value: str) -> str:
    """Read-path normalization mirrors write-path validation exactly — a
    lookup that normalizes differently than the write is a fork machine."""
    return value.strip().lower()


def _validated_note_text(value: str) -> str:
    if not value or not value.strip():
        raise NametagError("a note cannot be empty")
    if len(value) > MAX_NOTE_LEN:
        raise NametagError(
            f"note exceeds the {MAX_NOTE_LEN}-character cap — notes are short"
            " or they are noise; write several instead"
        )
    return value


def _validated_limit(limit: int) -> int:
    if limit < 1:
        raise NametagError("limit must be at least 1")
    return min(limit, MAX_RESULT_LIMIT)


def _escape_like(text: str) -> str:
    """Escape LIKE wildcards so user text is a literal fragment, not a pattern."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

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
    reporter TEXT REFERENCES nametags(uuid),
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
    """Platform-conventional location for the collection database.

    Linux and other unix-likes honor XDG_DATA_HOME (default ~/.local/share),
    macOS uses ~/Library/Application Support, Windows uses %APPDATA% (roaming:
    the collection is user-state that belongs with the user, not machine-local
    state) with the standard profile-relative fallback when the variable is
    absent. The NAMETAG_DB override is resolved by callers, not here — this
    function answers only where the default lives."""
    import os
    import sys

    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    else:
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
        import os

        self.db_path = Path(db_path)
        # Before the connect: sqlite creates the file on open, so afterwards
        # there is no telling a newborn database from a pre-existing one.
        self._preexisting = self.db_path.exists() and self.db_path.stat().st_size > 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # The collection is a social memory — notes about real people,
        # relationship stances, hearsay. It is private material by nature, so
        # the permissions are part of the schema, enforced at every open:
        # owner-only directory, owner-only file. WAL sidecars derive their
        # permissions from the main file. The directory is only tightened when
        # it is ours to govern — the dedicated 'nametag' directory; a custom
        # NAMETAG_DB living in shared space (say /tmp) must not have its
        # parent's permissions rewritten. POSIX-only hardening: on Windows the
        # profile tree is already owner-scoped through NTFS ACLs, and os.chmod
        # there only toggles the read-only bit — applying POSIX modes would be
        # theater, not protection.
        if os.name != "nt" and self.db_path.parent.name == "nametag":
            os.chmod(self.db_path.parent, 0o700)
        # check_same_thread=False because MCP servers run tool calls on worker
        # threads; the lock below serializes all access, which is correct for a
        # single-process store and cheap at this scale.
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # Tighten the moment the file exists, before schema or content lands
        # in it — the window between creation and hardening is exactly as
        # wide as the first write otherwise.
        if os.name != "nt" and self.db_path.exists():
            os.chmod(self.db_path, 0o600)
        # Busy timeout explicitly, first: the collection is shared across
        # concurrent server processes in real deployment — every agent session
        # spawns its own MCP server against the same database. WAL serializes
        # writers, but a writer that finds the lock held must WAIT rather than
        # fail, or the loser's bootstrap and first writes crash with
        # 'database is locked'. Writes here are tiny and rare; ten seconds of
        # patience is the correct price. The pragma is belt-and-braces beside
        # the connect timeout because pragma ordering is explicit.
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted content rather than leave it in free pages —
        # forgetting and renaming both deserve it, so the pragma belongs at
        # open, not inside individual verbs.
        self.conn.execute("PRAGMA secure_delete = ON")
        # Journal-mode conversion is the one operation SQLite does not retry
        # through the busy handler: a concurrent first-open holding the write
        # lock makes this pragma fail immediately with 'database is locked'.
        # The window exists only while the database is being created — once
        # the file is in WAL the pragma is a no-op — so a bounded retry with
        # the same patience budget as busy_timeout is the correct size of
        # machinery. No sleep scaling: the competing init finishes in
        # milliseconds.
        import time

        deadline = time.monotonic() + 10
        while True:
            try:
                self.conn.execute("PRAGMA journal_mode = WAL")
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or time.monotonic() > deadline:
                    raise
                time.sleep(0.02)
        # BEGIN IMMEDIATE for every transaction: all 'with conn' blocks here
        # wrap writes, and the distinction decides whether busy_timeout can do
        # its job. A deferred transaction reads first and upgrades to the
        # write lock mid-transaction — and SQLite answers an upgrade blocked
        # by another reader-turned-writer with an immediate BUSY regardless of
        # timeout, because waiting there could deadlock. Acquiring the write
        # lock at BEGIN moves the wait to a point where patience is possible.
        self.conn.isolation_level = "IMMEDIATE"
        # Schema DDL runs first and outside the transaction: it is idempotent
        # by construction (IF NOT EXISTS everywhere) and no user data exists
        # before the tables do. Everything that touches user data — migration,
        # vocabulary, bootstrap — is one atomic unit below: a crash anywhere
        # inside it rolls the world back to before the open, so no later open
        # ever sees half a migration and mistakes it for done.
        self.conn.executescript(SCHEMA)
        pending = self._migration_writes_pending()
        if pending and self._preexisting:
            self._migration_backup(pending)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._migrate()
            self._seed_vocabulary()
            self._bootstrap()
        except Exception:
            self.conn.rollback()
            self.conn.close()
            raise
        else:
            self.conn.commit()
        if os.name != "nt" and self.db_path.exists():
            os.chmod(self.db_path, 0o600)

    def _migration_backup(self, kind: str):
        """One owner-only copy beside the database, taken before the
        migration transaction opens. Two classes, because the stakes differ:
        schema copies are the only pre-migration state in existence and are
        never deleted or rotated — schema changes happen once per version
        upgrade, so they cannot fill a disk. Case-fix copies guard against a
        cosmetic rewrite, so one — the earliest, holding the least-rewritten
        data — is enough. The naming prefix is deliberately unusual and the
        stamp format exact: nothing here ever matches a file the owner made
        themselves, because deleting user files is worse than no backup."""
        if kind == "casefix":
            existing = list(self.db_path.parent.glob(f"{self.db_path.name}.pre-casefix-*"))
            if existing:
                return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        dest = self.db_path.with_name(f"{self.db_path.name}.pre-{kind}-{stamp}")
        target = sqlite3.connect(str(dest))
        try:
            self.conn.backup(target)
        finally:
            target.close()
        if os.name != "nt":
            os.chmod(dest, 0o600)

    def migration_backups_visible(self) -> list[str]:
        """Paths of migration backup copies next to this collection. Surfaced
        because they predate any forgetting: their content is frozen at
        migration time, and the owner deciding what happens to them must be
        able to find them."""
        out = []
        for kind in ("migration", "casefix"):
            out.extend(
                str(p)
                for p in sorted(self.db_path.parent.glob(f"{self.db_path.name}.pre-{kind}-*"))
            )
        return out

    def _migration_writes_pending(self) -> str | None:
        """Read-only detection of migration work, run before the transaction
        opens. Returns the class of work — 'migration' for schema changes,
        'casefix' for case repairs — or None when nothing will change. Counts
        only work that changes rows: a cross-entity collision that can only
        be journaled once and otherwise left in place is not enough, because
        backing up for it at every open would fill the disk for no gain.
        Schema work dominates: one copy before it covers everything the
        transaction will touch, case repairs included."""
        acct_cols = {
            row[1] for row in self.conn.execute("PRAGMA table_info(accounts)").fetchall()
        }
        if "reporter" not in acct_cols:
            return "migration"
        nt_cols = {
            row[1] for row in self.conn.execute("PRAGMA table_info(nametags)").fetchall()
        }
        if "provenance" not in nt_cols:
            return "migration"
        for acc in self.conn.execute(
            "SELECT uuid, nametag, platform, platform_id FROM accounts"
            " WHERE platform != lower(platform)"
        ).fetchall():
            siblings = self.conn.execute(
                "SELECT nametag FROM accounts WHERE lower(platform) = lower(?)"
                " AND platform_id = ?",
                (acc["platform"], acc["platform_id"]),
            ).fetchall()
            # Lone mixed-case rows lowercase; groups inside one entity merge.
            # Both are writes. Only cross-entity forks are not.
            if len(siblings) <= 1 or len({s["nametag"] for s in siblings}) == 1:
                return "casefix"
        return None

    def _alter_add(self, table: str, column_def: str):
        """ALTER TABLE ADD COLUMN tolerant of a concurrent first-open running
        the same migration — there is no IF NOT EXISTS for columns, so the
        loser's duplicate-column error is proof the column exists, not a
        failure. This is the same race bootstrap solves with INSERT OR
        IGNORE, one layer down."""
        try:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e):
                raise

    def _migrate(self):
        """Schema evolution for existing collections. CREATE TABLE IF NOT
        EXISTS never alters what is already there, so columns added after a
        database was born arrive through explicit migration. v1 additions:
        accounts.reporter — hearsay must name its source for accounts exactly
        as it always has for edges. v2: provenance and reporter on nametags —
        an accountless entity is still a claim, and a claim without its chain
        of custody reads as fact. Backfilled from the introduced event where
        one exists; entities with no introducing event stay null, which recall
        honestly shows as unknown."""
        cols = {
            row[1]
            for row in self.conn.execute("PRAGMA table_info(accounts)").fetchall()
        }
        if "reporter" not in cols:
            self._alter_add("accounts", "reporter TEXT REFERENCES nametags(uuid)")
        ncols = {
            row[1]
            for row in self.conn.execute("PRAGMA table_info(nametags)").fetchall()
        }
        if "provenance" not in ncols:
            self._alter_add("nametags", "provenance TEXT")
            self._alter_add("nametags", "reporter TEXT REFERENCES nametags(uuid)")
            for ev in self.conn.execute(
                "SELECT payload FROM events WHERE type = 'introduced' ORDER BY created_at, rowid"
            ).fetchall():
                try:
                    payload = json.loads(ev["payload"])
                except (ValueError, TypeError):
                    continue
                entity = payload.get("entity")
                prov = payload.get("provenance")
                if entity and prov in PROVENANCES:
                    # The journal is not the only evidence: an entity known
                    # through observation has witnessed accounts even when no
                    # introduced event exists or the event is mere hearsay.
                    # The strongest claim wins, exactly as it does live.
                    strongest_acc = self.conn.execute(
                        "SELECT provenance, reporter FROM accounts WHERE nametag = ?",
                        (entity,),
                    ).fetchall()
                    best, best_reporter = prov, payload.get("reporter")
                    for acc_row in strongest_acc:
                        strength = PROVENANCE_STRENGTH.get(acc_row["provenance"], 0)
                        if strength > PROVENANCE_STRENGTH[best]:
                            best, best_reporter = acc_row["provenance"], acc_row["reporter"]
                    prov = best
                    reporter = best_reporter
                    if reporter is not None:
                        exists = self.conn.execute(
                            "SELECT 1 FROM nametags WHERE uuid = ?", (reporter,)
                        ).fetchone()
                        if not exists:
                            reporter = None
                    self.conn.execute(
                        "UPDATE nametags SET provenance = ?, reporter = ?"
                        " WHERE uuid = ? AND provenance IS NULL",
                        (prov, reporter, entity),
                    )
            # Entities the journal never introduced — pure observations —
            # still carry witnessed evidence in their accounts.
            for ent_row in self.conn.execute(
                "SELECT uuid FROM nametags WHERE provenance IS NULL"
            ).fetchall():
                strongest = self.conn.execute(
                    "SELECT provenance, reporter FROM accounts WHERE nametag = ?"
                    " ORDER BY first_seen",
                    (ent_row["uuid"],),
                ).fetchall()
                best = None
                for acc_row in strongest:
                    if best is None or (
                        PROVENANCE_STRENGTH.get(acc_row["provenance"], 0)
                        > PROVENANCE_STRENGTH[best]
                    ):
                        best = acc_row["provenance"]
                if best is not None:
                    self.conn.execute(
                        "UPDATE nametags SET provenance = ? WHERE uuid = ?",
                        (best, ent_row["uuid"]),
                    )
        self._migrate_platform_case()

    def _migrate_platform_case(self):
        """Lowercase stored platform names; merge what provably is one account.

        Runs at every open, not once: a pre-fix server still running in
        another session can write mixed case after any migration day. Rows
        are grouped by (lowercased platform, platform id). Lone rows simply
        lowercase. Colliding rows inside ONE entity are the same account
        twice — merged without guessing: earliest first_seen, latest
        last_seen, strongest provenance with its reporter. Collisions across
        entities are genuine forks and stay in place, journaled once per
        pair so doctor can surface them and a human can repair them with
        unlink by account uuid."""
        rows = self.conn.execute(
            "SELECT * FROM accounts WHERE platform != lower(platform)"
        ).fetchall()
        if not rows:
            return
        groups = {}
        for acc in self.conn.execute("SELECT * FROM accounts").fetchall():
            groups.setdefault((acc["platform"].lower(), acc["platform_id"]), []).append(acc)
        for (low_plat, _pid), members in groups.items():
            if len(members) == 1:
                only = members[0]
                if only["platform"] != low_plat:
                    self.conn.execute(
                        "UPDATE accounts SET platform = ? WHERE uuid = ?",
                        (low_plat, only["uuid"]),
                    )
                continue
            entities = {m["nametag"] for m in members}
            if len(entities) == 1:
                # Same entity, same account, written twice by case drift:
                # merge is arithmetic, not judgment.
                survivor = max(
                    members,
                    key=lambda m: PROVENANCE_STRENGTH.get(m["provenance"], 0),
                )
                first = min(m["first_seen"] for m in members)
                last = max(m["last_seen"] for m in members)
                losers = [m for m in members if m["uuid"] != survivor["uuid"]]
                for loser in losers:
                    self.conn.execute(
                        "DELETE FROM accounts WHERE uuid = ?", (loser["uuid"],)
                    )
                self.conn.execute(
                    "UPDATE accounts SET platform = ?, first_seen = ?, last_seen = ?"
                    " WHERE uuid = ?",
                    (low_plat, first, last, survivor["uuid"]),
                )
                continue
            # Cross-entity collision: a genuine fork. The mixed-case rows
            # stay reachable by account uuid for repair; journal once per
            # pair so repeat opens do not flood the log.
            mixed = sorted({m["platform"] for m in members if m["platform"] != low_plat})
            if not mixed:
                continue
            member_uuids = sorted(m["uuid"] for m in members)
            already = False
            for ev in self.conn.execute(
                "SELECT payload FROM events WHERE type = 'platform_case_collision'"
            ).fetchall():
                try:
                    past = json.loads(ev["payload"])
                except (ValueError, TypeError):
                    continue
                if sorted(past.get("accounts", [])) == member_uuids:
                    already = True
                    break
            if not already:
                self._event(
                    "platform_case_collision",
                    {
                        "platform": low_plat,
                        "variants": sorted({m["platform"] for m in members}),
                        "accounts": [m["uuid"] for m in members],
                    },
                )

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
        its owner. Everything else is earned. INSERT OR IGNORE rather than
        check-then-insert: two processes opening a fresh database for the
        first time in the same instant both pass the emptiness check, and the
        partial unique index then crashes the loser with IntegrityError.
        Ignoring the conflict makes bootstrap idempotent — whoever inserts
        first owns the rows, and the shape of the world is identical either
        way."""
        now = _now()
        for to_self, kind in (("self", "agent"), ("owner", "human")):
            self.conn.execute(
                "INSERT OR IGNORE INTO nametags (uuid, kind, to_self, name, bio, created_at)"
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
        platform = _norm_platform_read(platform)
        platform_id = platform_id.strip()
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

    def _reporter_surface(self, reporter_uuid: str | None) -> dict | None:
        """A reporter is a who, not a bare uuid — recall surfaces it resolved,
        so the chain of custody is readable without a second round-trip."""
        if reporter_uuid is None:
            return None
        row = self.conn.execute(
            "SELECT uuid, name, kind FROM nametags WHERE uuid = ?", (reporter_uuid,)
        ).fetchone()
        if row is None:
            return {"uuid": reporter_uuid, "name": None, "kind": None}
        return {"uuid": row["uuid"], "name": row["name"], "kind": row["kind"]}

    RECALL_NOTES_CAP = 50
    RECALL_NOTES_BYTES = 8192

    @_locked
    def recall(self, ref: str, notes_offset: int = 0) -> dict:
        """The full tag: everything known about one entity."""
        if notes_offset < 0:
            raise NametagError(
                "notes_offset counts forward from the newest — negative is meaningless"
            )
        row = self._find(ref)
        out = self._compact(row)
        out["bio"] = row["bio"]
        out["created_at"] = row["created_at"]
        # The entity's own chain of custody: how it entered the collection.
        # null means the knowledge predates provenance tracking or came
        # through observation too early to say — shown honestly as unknown.
        out["provenance"] = row["provenance"]
        out["reporter"] = self._reporter_surface(row["reporter"])
        if row["provenance"] == "reported" and row["reporter"] is None:
            out["reporter_unavailable"] = True
        out["accounts"] = [
            {
                "uuid": a["uuid"],
                "platform": a["platform"],
                "platform_id": a["platform_id"],
                "provenance": a["provenance"],
                "reporter": self._reporter_surface(a["reporter"]),
                "first_seen": a["first_seen"],
                "last_seen": a["last_seen"],
            }
            for a in self.conn.execute(
                "SELECT * FROM accounts WHERE nametag = ? ORDER BY first_seen", (row["uuid"],)
            )
        ]
        # The full tag, within reason: recall answers inside a context
        # window, and fifty long notes are a novel. Both caps apply — count
        # and total bytes — and either one tripping truncates. The page
        # offset reaches back into older notes so nothing becomes
        # unreachable: a note that cannot be seen cannot be forgotten.
        note_rows = self.conn.execute(
            "SELECT rowid, * FROM notes WHERE nametag = ?"
            " ORDER BY created_at DESC, rowid DESC",
            (row["uuid"],),
        ).fetchall()
        total_notes = len(note_rows)
        page = note_rows[notes_offset:]
        kept = []
        bytes_kept = 0
        for n in page:
            if len(kept) >= self.RECALL_NOTES_CAP:
                break
            size = len(n["text"].encode("utf-8", "replace"))
            if kept and bytes_kept + size > self.RECALL_NOTES_BYTES:
                break
            kept.append(n)
            bytes_kept += size
        shown = sorted(kept, key=lambda n: (n["created_at"], n["rowid"]))
        out["notes"] = [
            {"uuid": n["uuid"], "text": n["text"], "created_at": n["created_at"]}
            for n in shown
        ]
        out["notes_total"] = total_notes
        out["notes_offset"] = notes_offset
        if total_notes > notes_offset + len(kept):
            out["notes_truncated"] = True
            out["notes_next_offset"] = notes_offset + len(kept)
        edges = []
        for e in self.conn.execute(
            "SELECT * FROM edges WHERE subject = ? OR object = ? ORDER BY first_seen",
            (row["uuid"], row["uuid"]),
        ):
            other_uuid = e["object"] if e["subject"] == row["uuid"] else e["subject"]
            other = self.conn.execute(
                "SELECT uuid, name, kind FROM nametags WHERE uuid = ?", (other_uuid,)
            ).fetchone()
            if e["type"] in SYMMETRIC_EDGE_TYPES:
                direction = "mutual"
            elif e["subject"] == row["uuid"]:
                direction = "outgoing"
            else:
                direction = "incoming"
            edges.append(
                {
                    "uuid": e["uuid"],
                    "type": e["type"],
                    "direction": direction,
                    "other": {"uuid": other["uuid"], "name": other["name"], "kind": other["kind"]},
                    "provenance": e["provenance"],
                    "reporter": self._reporter_surface(e["reporter"]),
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
        if not text:
            raise NametagError("lookup text cannot be empty")
        limit = _validated_limit(limit)
        # The text is a literal fragment, not a pattern — unescaped wildcards
        # would make lookup('%') match everything and call it a search.
        like = f"%{_escape_like(text)}%"
        # Ranked, not merely filtered: what survives in memory is often the
        # substance, but when the being remembers the NAME, the person must
        # not drown under older rows whose notes merely mention it. Exact
        # names lead, direct name/handle matches follow, note-only hits tail.
        rows = self.conn.execute(
            "SELECT DISTINCT n.*, CASE"
            " WHEN lower(n.name) = lower(?) THEN 0"
            " WHEN (n.name IS NOT NULL AND n.name LIKE ? ESCAPE '\\')"
            "  OR EXISTS (SELECT 1 FROM accounts ac WHERE ac.nametag = n.uuid"
            "  AND ac.platform_id LIKE ? ESCAPE '\\') THEN 1"
            " ELSE 2 END AS rank"
            " FROM nametags n"
            " LEFT JOIN accounts a ON a.nametag = n.uuid"
            " WHERE (n.name IS NOT NULL AND n.name LIKE ? ESCAPE '\\')"
            " OR a.platform_id LIKE ? ESCAPE '\\'"
            " OR EXISTS (SELECT 1 FROM notes nt WHERE nt.nametag = n.uuid"
            " AND nt.text LIKE ? ESCAPE '\\')"
            " ORDER BY rank, n.created_at LIMIT ?",
            (text, like, like, like, like, like, limit),
        ).fetchall()
        out = []
        lowered = text.lower()
        for r in rows:
            entry = self._compact(r)
            direct = r["name"] is not None and lowered in r["name"].lower()
            if not direct:
                direct = self.conn.execute(
                    "SELECT 1 FROM accounts WHERE nametag = ?"
                    " AND platform_id LIKE ? ESCAPE '\\' LIMIT 1",
                    (r["uuid"], like),
                ).fetchone() is not None
            if not direct:
                hit = self.conn.execute(
                    "SELECT text FROM notes WHERE nametag = ? AND text LIKE ? ESCAPE '\\'"
                    " ORDER BY created_at LIMIT 1",
                    (r["uuid"], like),
                ).fetchone()
                if hit:
                    # The excerpt exists so the hit can be judged without a
                    # second round-trip — which means it must contain the
                    # match, not merely the note's opening words.
                    excerpt = hit["text"]
                    pos = excerpt.lower().find(lowered)
                    if len(excerpt) > 140 and pos >= 0:
                        start = max(0, pos - 60)
                        end = min(len(excerpt), pos + 80)
                        head = "…" if start else ""
                        tail = "…" if end < len(hit["text"]) else ""
                        excerpt = head + excerpt[start:end].strip() + tail
                    elif len(excerpt) > 140:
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
        limit = _validated_limit(limit)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT n.*, MAX(a.last_seen) AS seen_last FROM nametags n"
            f" LEFT JOIN accounts a ON a.nametag = n.uuid"
            f" {where} GROUP BY n.uuid"
            f" ORDER BY seen_last DESC NULLS LAST, n.created_at DESC, n.rowid DESC LIMIT ?",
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
            # Stored timestamps are always UTC, so a lexicographic comparison
            # only means chronological truth if the input is normalized to UTC
            # first — valid ISO offsets otherwise compare wrong.
            try:
                parsed = datetime.fromisoformat(since.replace("Z", "+00:00"))
            except ValueError:
                raise NametagError(f"since must be an ISO timestamp, got '{since}'") from None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            since_utc = parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
            clauses.append("created_at > ?")
            params.append(since_utc)
        if type_ is not None:
            clauses.append("type = ?")
            params.append(type_)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = _validated_limit(limit)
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

    def _reporter_for(self, provenance: str, reporter_ref: str | None) -> str | None:
        """Hearsay must name its source. The same rule the edges table was
        born with applies to accounts: reported provenance without a reporter
        is a claim with its chain of custody cut."""
        if reporter_ref is not None:
            return self._find(reporter_ref)["uuid"]
        if provenance == "reported":
            raise NametagError("provenance=reported requires a reporter")
        return None

    def _strengthen(self, table: str, row_uuid: str, entity_uuid: str,
                    provenance: str, reporter_uuid: str | None, now: str) -> str | None:
        """Raise provenance when stronger evidence arrives; never lower it.

        Returns the old provenance when a strengthening happened (caller
        journals), None otherwise. Once a claim outgrows hearsay the reporter
        clears: witnessed or asserted truth no longer stands on who said it.
        The entity's own provenance follows the strongest evidence about it.
        """
        row = self.conn.execute(
            f"SELECT provenance FROM {table} WHERE uuid = ?", (row_uuid,)
        ).fetchone()
        old_prov = row["provenance"]
        if PROVENANCE_STRENGTH[provenance] <= PROVENANCE_STRENGTH[old_prov]:
            return None
        new_reporter = reporter_uuid if provenance == "reported" else None
        self.conn.execute(
            f"UPDATE {table} SET provenance = ?, reporter = ? WHERE uuid = ?",
            (provenance, new_reporter, row_uuid),
        )
        ent = (
            self.conn.execute(
                "SELECT provenance FROM nametags WHERE uuid = ?", (entity_uuid,)
            ).fetchone()
            if entity_uuid is not None
            else None
        )
        if ent and (
            ent["provenance"] is None
            or PROVENANCE_STRENGTH[provenance] > PROVENANCE_STRENGTH[ent["provenance"]]
        ):
            self.conn.execute(
                "UPDATE nametags SET provenance = ?, reporter = ? WHERE uuid = ?",
                (provenance, new_reporter, entity_uuid),
            )
        return old_prov

    def _journal_strengthened(self, entity_uuid: str, subject: str,
                              from_prov: str, to_prov: str):
        self._event(
            "provenance_strengthened",
            {
                "entity": entity_uuid,
                "subject": subject,
                "from": from_prov,
                "to": to_prov,
            },
        )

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
        platform = _validated_platform(platform)
        platform_id = _validated_id(platform_id, "platform_id")
        now = _now()
        acc = self.conn.execute(
            "SELECT * FROM accounts WHERE platform = ? AND platform_id = ?",
            (platform, platform_id),
        ).fetchone()
        if acc:
            # Recurrence thickens the timestamp: evidence, not a new fact.
            # The exception is a kind supplied on repeat when the entity is
            # still unknown — that is new information, not recurrence, and
            # discarding it would be the one place in the write path where
            # knowledge silently dies. Fill when unknown, never overwrite a
            # known kind, and journal the fill because it is a semantic write
            # — the silence rule covers thickening, not learning.
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (acc["nametag"],)
            ).fetchone()
            kind_filled = (
                kind if kind is not None and row["kind"] == "unknown" else None
            )
            with self.conn:
                self.conn.execute(
                    "UPDATE accounts SET last_seen = ? WHERE uuid = ?", (now, acc["uuid"])
                )
                # Witnessing is the strongest evidence there is: any account
                # seen first-hand outgrows hearsay and assertion alike.
                old_prov = self._strengthen(
                    "accounts", acc["uuid"], acc["nametag"], "observed", None, now
                )
                if old_prov is not None:
                    self._journal_strengthened(
                        acc["nametag"], f"{platform}/{platform_id}", old_prov, "observed"
                    )
                if kind_filled is not None:
                    self.conn.execute(
                        "UPDATE nametags SET kind = ? WHERE uuid = ?",
                        (kind_filled, acc["nametag"]),
                    )
                    self._event(
                        "observed",
                        {
                            "entity": acc["nametag"],
                            "platform": platform,
                            "platform_id": platform_id,
                            "recurrence": True,
                            "kind_filled": kind_filled,
                        },
                    )
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (acc["nametag"],)
            ).fetchone()
            out = self._compact(row)
            out["created"] = False
            return out
        entity_uuid = _uuid()
        with self.conn:
            self.conn.execute(
                "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at,"
                " provenance, reporter) VALUES (?, ?, NULL, NULL, NULL, ?, 'observed', NULL)",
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
                    (_uuid(), entity_uuid, f"first noticed: {_validated_note_text(context)}", now),
                )
            self._event(
                "observed",
                {"entity": entity_uuid, "platform": platform, "platform_id": platform_id},
            )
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
        text = _validated_note_text(text)
        note_uuid, now = _uuid(), _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO notes (uuid, nametag, text, created_at) VALUES (?, ?, ?, ?)",
                (note_uuid, row["uuid"], text, now),
            )
            self._event(
                "noted", {"entity": row["uuid"], "note": note_uuid}
            )
        return {"uuid": note_uuid, "entity": row["uuid"], "created_at": now}

    @_locked
    def name(self, ref: str, new_name: str) -> dict:
        """Christening. A display name is the being's to give and to change;
        the event log keeps the lineage."""
        row = self._find(ref)
        new_name = _validated_name(new_name)
        previous = row["name"]
        if previous == new_name:
            return {"entity": row["uuid"], "name": new_name, "changed": False}
        with self.conn:
            self.conn.execute(
                "UPDATE nametags SET name = ? WHERE uuid = ?", (new_name, row["uuid"])
            )
            self._event(
                "named", {"entity": row["uuid"], "name": new_name, "previous": previous}
            )
        out = {"entity": row["uuid"], "name": new_name, "changed": True, "previous": previous}
        shared = self._same_name_uuids(new_name, exclude=row["uuid"])
        if shared:
            out["same_name"] = shared
        return out

    @_locked
    def describe(self, ref: str, bio: str | None) -> dict:
        """Set the entity's bio: the one-paragraph sketch of who they are,
        in the being's own words. None clears it. Unlike notes — which
        accumulate — the bio is the current sketch and replacing it is the
        point; the journal keeps the lineage of the act, not the text."""
        row = self._find(ref)
        if bio is not None:
            bio = _strip_controls(bio).strip()
            if len(bio) > MAX_NOTE_LEN:
                raise NametagError(f"bio exceeds the {MAX_NOTE_LEN}-character cap")
            if not bio:
                bio = None
        with self.conn:
            self.conn.execute(
                "UPDATE nametags SET bio = ? WHERE uuid = ?", (bio, row["uuid"])
            )
            self._event(
                "described",
                {"entity": row["uuid"], "cleared": bio is None},
            )
        return {"entity": row["uuid"], "bio": bio}

    @_locked
    def introduce(
        self,
        platform: str | None,
        platform_id: str | None,
        name: str,
        kind: str,
        provenance: str = "asserted",
        reporter_ref: str | None = None,
    ) -> dict:
        """Assertion-shaped creation: the entity presented itself or the owner
        pointed. If the account is already known from observation, the blank tag
        is upgraded in place rather than duplicated — the 'oh, THAT's who that
        was' moment.

        platform/platform_id may both be omitted: a report does not always
        carry an account token, and a being known only by reputation still
        enters the collection — hearsay is honest when labelled. When a later
        introduction arrives carrying an account and the exact name of a
        reputation-only entity, the account attaches to it in place — but only
        down the trust ladder: the match must be a single stranger row, the
        provenance asserted or observed, and the name unshared with any other
        entity. self, owner, kin and familiar gain accounts only through an
        explicit link; reported never moves identity; ambiguity is an error
        naming the candidates, never a silent pick. Accountless duplicates can
        never be told apart or merged, so an exact same-name accountless
        entity existing already is an error, not a second row."""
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
        name = _validated_name(name)
        reporter_uuid = self._reporter_for(provenance, reporter_ref)
        now = _now()
        if platform is not None:
            platform = _validated_platform(platform)
            platform_id = _validated_id(platform_id, "platform_id")
        if platform is None:
            # The guard must match resolution semantics exactly: resolution is
            # case-insensitive, so a case-variant duplicate would bypass a
            # case-exact guard only to collide later in _find. (Both are
            # ASCII-folded by SQLite's lower() — full Unicode casefolding is
            # a documented platform limitation, not a solved problem.)
            existing = self.conn.execute(
                "SELECT uuid FROM nametags WHERE name IS NOT NULL"
                " AND lower(name) = lower(?)",
                (name,),
            ).fetchone()
            if existing:
                raise NametagError(
                    f"an entity named '{name}' already exists ({existing['uuid']}); "
                    "accountless duplicates can never be told apart — use note, "
                    "or link when an account token surfaces"
                )
            entity_uuid = _uuid()
            with self.conn:
                self.conn.execute(
                    "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at,"
                    " provenance, reporter) VALUES (?, ?, NULL, ?, NULL, ?, ?, ?)",
                    (entity_uuid, kind, name, now, provenance, reporter_uuid),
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
                        "reporter": reporter_uuid,
                    },
                )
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
            # Provenance only strengthens: a re-introduction may raise hearsay
            # to assertion or assertion to witnessing, never the reverse.
            old_prov = acc["provenance"]
            new_prov = (
                provenance
                if PROVENANCE_STRENGTH[provenance] > PROVENANCE_STRENGTH[old_prov]
                else old_prov
            )
            new_reporter = reporter_uuid if new_prov != old_prov else acc["reporter"]
            with self.conn:
                self.conn.execute(
                    "UPDATE nametags SET name = ?, kind = ? WHERE uuid = ?",
                    (new_name, new_kind, entity_uuid),
                )
                self.conn.execute(
                    "UPDATE accounts SET last_seen = ?, provenance = ?, reporter = ?"
                    " WHERE uuid = ?",
                    (now, new_prov, new_reporter, acc["uuid"]),
                )
                if new_prov != old_prov:
                    ent_row = self.conn.execute(
                        "SELECT provenance FROM nametags WHERE uuid = ?", (entity_uuid,)
                    ).fetchone()
                    if ent_row["provenance"] is None or (
                        PROVENANCE_STRENGTH[new_prov]
                        > PROVENANCE_STRENGTH[ent_row["provenance"]]
                    ):
                        self.conn.execute(
                            "UPDATE nametags SET provenance = ?, reporter = ? WHERE uuid = ?",
                            (new_prov, new_reporter, entity_uuid),
                        )
                # The journal records what storage kept, not what the input
                # claimed — an event that reports rejected values is not an
                # audit trail, it is a fabrication. Rejected inputs are kept
                # alongside as evidence of what was claimed.
                payload = {
                    "entity": entity_uuid,
                    "name": new_name,
                    "kind": new_kind,
                    "upgraded": True,
                    "provenance": new_prov,
                }
                if new_prov != old_prov:
                    payload["provenance_strengthened_from"] = old_prov
                if name != new_name:
                    payload["input_name"] = name
                if kind != new_kind:
                    payload["input_kind"] = kind
                self._event("introduced", payload)
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
            ).fetchone()
            out = self._compact(row)
            out["upgraded"] = True
            if new_name:
                shared = self._same_name_uuids(new_name, exclude=entity_uuid)
                if shared:
                    out["same_name"] = shared
            return out
        # The reputation gains a face — but only down the trust ladder below.
        # The claim of sameness in a name equality is exactly as strong as the
        # provenance carrying it, and identity capture through a namesake is
        # the one outcome worse than a fork.
        matches = self.conn.execute(
            "SELECT n.* FROM nametags n"
            " WHERE n.name IS NOT NULL AND lower(n.name) = lower(?)"
            " AND NOT EXISTS (SELECT 1 FROM accounts a WHERE a.nametag = n.uuid)",
            (name,),
        ).fetchall()
        # The trust ladder for identity attachment. The frame of reference —
        # self and owner — and the trusted circle — kin and familiar — never
        # gain accounts through an introduction: 'asserted' is the default
        # provenance and covers any stranger naming themselves, so attaching
        # by name alone would hand identity capture to exactly the population
        # it must protect. Those rows gain accounts only through an explicit
        # link. Hearsay never moves identity either: 'reported' is a third
        # party's claim, and attaching on it would let rumor glue an account
        # to a being. Several accountless namesakes can never be told apart,
        # so a multi-match is an error with candidates, never a silent pick.
        # What remains is the feature's legitimate heart: a single stranger
        # row, asserted or observed — reputation first, face later.
        blocked = [
            m for m in matches
            if m["to_self"] in ("self", "owner", "kin", "familiar")
        ]
        total_named = self.conn.execute(
            "SELECT COUNT(*) c FROM nametags"
            " WHERE name IS NOT NULL AND lower(name) = lower(?)",
            (name,),
        ).fetchone()["c"]
        # Even a single accountless stranger match is a guess when the name is
        # shared with account-carrying rows: the introduction might belong to
        # either. Attachment by name is safe only when the match is the one
        # and only bearer of that name.
        ambiguous = len(matches) == 1 and total_named > 1
        if blocked or len(matches) > 1 or ambiguous or (matches and provenance == "reported"):
            candidates = self.conn.execute(
                "SELECT uuid, to_self FROM nametags"
                " WHERE name IS NOT NULL AND lower(name) = lower(?)",
                (name,),
            ).fetchall()
            listing = "; ".join(
                f"{c['uuid']} ({c['to_self'] or 'stranger'})" for c in candidates
            )
            raise NametagError(
                f"'{name}' must not gain an account by name here — "
                f"candidates: {listing}. If this IS the same being, use link "
                f"with the uuid; if not, introduce under a distinguishable name."
            )
        match = matches[0] if matches else None
        if match:
            entity_uuid = match["uuid"]
            new_kind = match["kind"] if match["kind"] != "unknown" else kind
            with self.conn:
                if new_kind != match["kind"]:
                    self.conn.execute(
                        "UPDATE nametags SET kind = ? WHERE uuid = ?",
                        (new_kind, entity_uuid),
                    )
                self.conn.execute(
                    "INSERT INTO accounts (uuid, nametag, platform, platform_id,"
                    " provenance, reporter, first_seen, last_seen)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (_uuid(), entity_uuid, platform, platform_id,
                     provenance, reporter_uuid, now, now),
                )
                ent_prov = match["provenance"]
                if ent_prov is None or (
                    PROVENANCE_STRENGTH[provenance] > PROVENANCE_STRENGTH[ent_prov]
                ):
                    self.conn.execute(
                        "UPDATE nametags SET provenance = ?, reporter = ? WHERE uuid = ?",
                        (provenance, reporter_uuid if provenance == "reported" else None,
                         entity_uuid),
                    )
                payload = {
                    "entity": entity_uuid,
                    "name": name,
                    "kind": new_kind,
                    "upgraded": True,
                    "account_attached": True,
                    "provenance": provenance,
                    "reporter": reporter_uuid,
                }
                if kind != new_kind:
                    payload["input_kind"] = kind
                self._event("introduced", payload)
            row = self.conn.execute(
                "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
            ).fetchone()
            out = self._compact(row)
            out["upgraded"] = True
            out["account_attached"] = True
            return out

        entity_uuid = _uuid()
        with self.conn:
            self.conn.execute(
                "INSERT INTO nametags (uuid, kind, to_self, name, bio, created_at,"
                " provenance, reporter) VALUES (?, ?, NULL, ?, NULL, ?, ?, ?)",
                (entity_uuid, kind, name, now, provenance, reporter_uuid),
            )
            self.conn.execute(
                "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
                " reporter, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (_uuid(), entity_uuid, platform, platform_id, provenance, reporter_uuid, now, now),
            )
            self._event(
                "introduced",
                {
                    "entity": entity_uuid,
                    "name": name,
                    "kind": kind,
                    "upgraded": False,
                    "provenance": provenance,
                    "reporter": reporter_uuid,
                },
            )
        row = self.conn.execute(
            "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
        ).fetchone()
        out = self._compact(row)
        out["upgraded"] = False
        shared = self._same_name_uuids(name, exclude=entity_uuid)
        if shared:
            out["same_name"] = shared
        return out

    def _same_name_uuids(self, name: str, exclude: str) -> list[str]:
        """Uuids of other entities sharing this display name, for honest
        reporting. Shared names are legitimate — two people can be called the
        same — but hiding the collision would be the silent fork's twin."""
        return [
            r["uuid"]
            for r in self.conn.execute(
                "SELECT uuid FROM nametags WHERE uuid != ?"
                " AND name IS NOT NULL AND lower(name) = lower(?)",
                (exclude, name),
            )
        ]

    @_locked
    def link(
        self,
        ref: str,
        platform: str,
        platform_id: str,
        provenance: str = "observed",
        reporter_ref: str | None = None,
    ) -> dict:
        """This account is also them. A conflicting existing link is the merge
        problem, which is deliberately out of scope: it is reported, never
        silently rewritten."""
        if provenance not in PROVENANCES:
            raise NametagError(
                f"unknown provenance '{provenance}'; valid: {', '.join(PROVENANCES)}"
            )
        platform = _validated_platform(platform)
        platform_id = _validated_id(platform_id, "platform_id")
        row = self._find(ref)
        reporter_uuid = self._reporter_for(provenance, reporter_ref)
        acc = self.conn.execute(
            "SELECT * FROM accounts WHERE platform = ? AND platform_id = ?",
            (platform, platform_id),
        ).fetchone()
        now = _now()
        if acc:
            if acc["nametag"] == row["uuid"]:
                with self.conn:
                    self.conn.execute(
                        "UPDATE accounts SET last_seen = ? WHERE uuid = ?", (now, acc["uuid"])
                    )
                    old_prov = self._strengthen(
                        "accounts", acc["uuid"], row["uuid"], provenance, reporter_uuid, now
                    )
                    if old_prov is not None:
                        self._journal_strengthened(
                            row["uuid"], f"{platform}/{platform_id}", old_prov, provenance
                        )
                return {"entity": row["uuid"], "linked": False, "already_known": True}
            raise NametagError(
                f"conflict: {platform}/{platform_id} is already linked to a different"
                f" entity ({acc['nametag']}). If both are the same being, that is a"
                " merge — deliberately not supported yet. Investigate before acting."
            )
        account_uuid = _uuid()
        with self.conn:
            self.conn.execute(
                "INSERT INTO accounts (uuid, nametag, platform, platform_id, provenance,"
                " reporter, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (account_uuid, row["uuid"], platform, platform_id, provenance,
                 reporter_uuid, now, now),
            )
            # A fresh account is fresh evidence about the being itself: the
            # entity's provenance follows the strongest claim about it, here
            # exactly as it does when an existing account strengthens.
            ent_prov = row["provenance"]
            if ent_prov is None or (
                PROVENANCE_STRENGTH[provenance] > PROVENANCE_STRENGTH[ent_prov]
            ):
                self.conn.execute(
                    "UPDATE nametags SET provenance = ?, reporter = ? WHERE uuid = ?",
                    (provenance, reporter_uuid if provenance == "reported" else None,
                     row["uuid"]),
                )
            self._event(
                "linked",
                {
                    "entity": row["uuid"],
                    "platform": platform,
                    "platform_id": platform_id,
                    "provenance": provenance,
                    "reporter": reporter_uuid,
                },
            )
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
        with self.conn:
            self.conn.execute(
                "UPDATE nametags SET to_self = ? WHERE uuid = ?", (target, row["uuid"])
            )
            self._event(
                "relation_changed",
                {"entity": row["uuid"], "from": previous, "to": relation},
            )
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
        # Symmetric facts have no direction: kin, friend, peer, co_present are
        # canonicalized so one fact is exactly one row regardless of the order
        # the being happened to write the endpoints in. Directional types
        # (owns, serves) keep their direction — the direction IS the fact.
        su, ou = subject["uuid"], obj["uuid"]
        if type_ in SYMMETRIC_EDGE_TYPES and su > ou:
            su, ou = ou, su
        edge = self.conn.execute(
            "SELECT * FROM edges WHERE subject = ? AND object = ? AND type = ?",
            (su, ou, type_),
        ).fetchone()
        if edge:
            with self.conn:
                self.conn.execute(
                    "UPDATE edges SET last_seen = ? WHERE uuid = ?", (now, edge["uuid"])
                )
                old_prov = self._strengthen(
                    "edges", edge["uuid"], None, provenance, reporter_uuid, now
                )
                if old_prov is not None:
                    self._journal_strengthened(
                        su, f"{type_} edge", old_prov, provenance
                    )
            return {"edge": edge["uuid"], "created": False}
        edge_uuid = _uuid()
        with self.conn:
            self.conn.execute(
                "INSERT INTO edges (uuid, subject, object, type, provenance, reporter,"
                " first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (edge_uuid, su, ou, type_, provenance, reporter_uuid, now, now),
            )
            self._event(
                "related",
                {
                    "subject": su,
                    "object": ou,
                    "type": type_,
                    "provenance": provenance,
                    "reporter": reporter_uuid,
                },
            )
        return {"edge": edge_uuid, "created": True}

    # ------------------------------------------------------------------
    # removal — deliberate undo, journaled without the removed content
    # ------------------------------------------------------------------

    @_locked
    def unlink(
        self,
        platform: str | None = None,
        platform_id: str | None = None,
        account_uuid: str | None = None,
    ) -> dict:
        """This account is not them after all. Addressable by platform pair
        or by account uuid — the uuid is the only handle when the stored pair
        itself is malformed. An unnamed entity losing its last account would
        become a row nobody can find; that is a forgetting, not an unlink,
        and the error says so."""
        by_uuid = account_uuid is not None
        by_pair = platform is not None or platform_id is not None
        if by_uuid == by_pair or (by_pair and (platform is None or platform_id is None)):
            raise NametagError(
                "unlink takes either an account uuid or a platform pair, not both"
            )
        if by_uuid:
            acc = self.conn.execute(
                "SELECT * FROM accounts WHERE uuid = ?", (account_uuid,)
            ).fetchone()
        else:
            acc = self.conn.execute(
                "SELECT * FROM accounts WHERE platform = ? AND platform_id = ?",
                (_norm_platform_read(platform), platform_id.strip()),
            ).fetchone()
        if not acc:
            raise NametagError("no such account")
        entity = self.conn.execute(
            "SELECT * FROM nametags WHERE uuid = ?", (acc["nametag"],)
        ).fetchone()
        remaining = self.conn.execute(
            "SELECT COUNT(*) c FROM accounts WHERE nametag = ?",
            (entity["uuid"],),
        ).fetchone()["c"]
        if remaining == 1 and entity["name"] is None:
            raise NametagError(
                "unlinking the only account of an unnamed entity strands a row"
                " nobody can find — if the being should be gone entirely,"
                " use forget_entity with the uuid"
            )
        with self.conn:
            self.conn.execute("DELETE FROM accounts WHERE uuid = ?", (acc["uuid"],))
            self._event(
                "unlinked",
                {"entity": entity["uuid"], "account": acc["uuid"]},
            )
        self._checkpoint_quietly()
        return {"entity": entity["uuid"], "unlinked": True}

    @_locked
    def unrelate(
        self,
        edge_uuid: str | None = None,
        subject_ref: str | None = None,
        object_ref: str | None = None,
        relation_type: str | None = None,
    ) -> dict:
        """This relation does not hold. Edge uuid preferred — recall exposes
        it; the triple form resolves through the same canonicalization relate
        uses, so symmetric types match regardless of endpoint order."""
        if edge_uuid is not None:
            edge = self.conn.execute(
                "SELECT * FROM edges WHERE uuid = ?", (edge_uuid,)
            ).fetchone()
        elif subject_ref and object_ref and relation_type:
            subject = self._find(subject_ref)
            obj = self._find(object_ref)
            su, ou = subject["uuid"], obj["uuid"]
            if relation_type in SYMMETRIC_EDGE_TYPES and su > ou:
                su, ou = ou, su
            edge = self.conn.execute(
                "SELECT * FROM edges WHERE subject = ? AND object = ? AND type = ?",
                (su, ou, relation_type),
            ).fetchone()
        else:
            raise NametagError(
                "unrelate takes an edge uuid or subject, object and relation type"
            )
        if not edge:
            raise NametagError("no such edge")
        with self.conn:
            self.conn.execute("DELETE FROM edges WHERE uuid = ?", (edge["uuid"],))
            self._event("unrelated", {"edge": edge["uuid"]})
        self._checkpoint_quietly()
        return {"unrelated": True}

    @_locked
    def forget_note(self, note_uuid: str) -> dict:
        """This note should never have been written — a secret, a wrong fact,
        a confidence recorded in the wrong place. The journal already carries
        notes only by uuid, so the text leaves no trace there."""
        note = self.conn.execute(
            "SELECT * FROM notes WHERE uuid = ?", (note_uuid,)
        ).fetchone()
        if not note:
            raise NametagError("no such note")
        with self.conn:
            self.conn.execute("DELETE FROM notes WHERE uuid = ?", (note_uuid,))
            self._event(
                "note_forgotten", {"entity": note["nametag"], "note": note_uuid}
            )
        self._checkpoint_quietly()
        return {"forgotten": True, "note": note_uuid}

    def _checkpoint_quietly(self) -> bool:
        """Best-effort WAL truncation after a forgetting. Another open session
        can hold the checkpoint back; the removal stands either way, and the
        residue in the wal is a documented limitation, not a failure. Runs on
        a short timeout — the store lock is held, and making a remover wait
        ten seconds for a cosmetic truncation is the wrong trade. Returns
        whether the truncation completed."""
        completed = False
        try:
            self.conn.execute("PRAGMA busy_timeout = 200")
            row = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            completed = row is not None and not row[0]
        except sqlite3.OperationalError:
            pass
        finally:
            self.conn.execute("PRAGMA busy_timeout = 10000")
        return completed

    # Keys in event payloads that carry outsider-influenced content. The
    # redaction below overwrites these values wholesale inside the forgotten
    # entity's own events — never by substring, never in anyone else's
    # history, never touching uuids, types or times. The map is per event
    # type because the same key name means different things across types:
    # 'subject' is a uuid in edge events but a platform/handle string in
    # provenance_strengthened, and the handle is exactly what forgetting
    # must erase.
    JOURNAL_CONTENT_KEYS = ("name", "previous", "input_name", "platform_id")
    JOURNAL_CONTENT_KEYS_BY_TYPE = {
        "provenance_strengthened": JOURNAL_CONTENT_KEYS + ("subject",),
    }

    def _redact_event_payload(self, payload: dict, entity_uuid: str,
                              event_type: str | None = None) -> dict:
        """Structural redaction of one journal payload. Only events whose
        entity IS the forgotten uuid — or whose edge endpoints include it —
        are touched at all; inside those, only the content keys are blanked.
        Substring replacement is out of the question: a one-character name
        or handle would rewrite other people's names and uuids in their own
        history, and the outsider chooses the name."""
        touches = (
            payload.get("entity") == entity_uuid
            or payload.get("subject") == entity_uuid
            or payload.get("object") == entity_uuid
        )
        if not touches:
            return payload
        out = dict(payload)
        keys = self.JOURNAL_CONTENT_KEYS_BY_TYPE.get(event_type, self.JOURNAL_CONTENT_KEYS)
        for key in keys:
            if key in out and isinstance(out[key], str):
                out[key] = "[forgotten]"
        return out

    @_locked
    def forget_entity(self, entity_uuid: str) -> dict:
        """This person asked to be forgotten, or this row should never have
        existed. Total within the collection: accounts, edges, notes and the
        row itself go; other rows' reporter references to them clear while
        keeping provenance honest; the journal keeps the acts but loses the
        names and handles. uuid only — the one act with no way back accepts
        no ambiguity about its target. self and owner are never forgettable:
        a memory without its frame of reference is not a memory."""
        row = self.conn.execute(
            "SELECT * FROM nametags WHERE uuid = ?", (entity_uuid,)
        ).fetchone()
        if not row:
            raise NametagError("no entity with that uuid")
        if row["to_self"] in ("self", "owner"):
            raise NametagError(
                f"the {row['to_self']} row is the frame of reference itself"
                " and cannot be forgotten"
            )
        with self.conn:
            # Other rows' hearsay chains pointing here must not dangle; the
            # provenance stays 'reported' — the source being forgotten does
            # not retroactively un-report the claim.
            for table in ("accounts", "edges", "nametags"):
                self.conn.execute(
                    f"UPDATE {table} SET reporter = NULL WHERE reporter = ?",
                    (entity_uuid,),
                )
            self.conn.execute(
                "DELETE FROM edges WHERE subject = ? OR object = ?",
                (entity_uuid, entity_uuid),
            )
            self.conn.execute("DELETE FROM notes WHERE nametag = ?", (entity_uuid,))
            self.conn.execute("DELETE FROM accounts WHERE nametag = ?", (entity_uuid,))
            self.conn.execute("DELETE FROM nametags WHERE uuid = ?", (entity_uuid,))
            # Redact the journal structurally: only this entity's own events,
            # only the content keys, values overwritten wholesale. Everyone
            # else's history stays byte-identical.
            for ev in self.conn.execute("SELECT uuid, type, payload FROM events").fetchall():
                try:
                    payload = json.loads(ev["payload"])
                except (ValueError, TypeError):
                    continue
                redacted = self._redact_event_payload(payload, entity_uuid, ev["type"])
                if redacted is not payload:
                    self.conn.execute(
                        "UPDATE events SET payload = ? WHERE uuid = ?",
                        (json.dumps(redacted), ev["uuid"]),
                    )
            self._event("entity_forgotten", {"entity": entity_uuid})
        self._checkpoint_quietly()
        out = {"forgotten": True, "entity": entity_uuid}
        backups = self.migration_backups_visible()
        if backups:
            # These predate the forgetting by construction — their content is
            # frozen at migration time, and erasing them is the owner's call,
            # not the collection's. But the forgetting is incomplete while
            # they exist, and silent incompleteness is a lie.
            out["backup_files"] = backups
        return out
