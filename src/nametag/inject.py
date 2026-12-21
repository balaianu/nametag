"""Identity injection for agent session hooks.

Renders the being's orientation — its own name, its owner's, and a one-line
census of the collection — as hook output a session-start mechanism can inject
into a fresh context. The census exists because a being cannot decide to look
someone up if it does not suspect the tag exists: recognition requires knowing
that you know, and birth is the cheapest place to learn it. Everything is read
live from the database on every fire: renaming is a supported act, and a
hardcoded injection would lie from the first rechristening onward.

The read is strictly read-only: no writes, no bootstrap, no migrations —
orientation is a read, never an act. (WAL-mode databases create transient
-shm/-wal sidecars on open even for readers; those are sqlite's operational
artifacts, not data writes, and on a read-only directory the hook correctly
degrades to silence.)

The module never blocks a session: any failure — missing database, unreadable
file, corrupt rows — prints an empty injection and exits 0. It is stdlib-only
and platform-neutral by construction, so the same invocation wires into any
agent hook system on any OS:

    python -m nametag.inject SessionStart

stdin carries the hook event payload; it is consumed and unused. stdout is a
single JSON object in the hookSpecificOutput shape that devin and claude-code
speak; other agents can adapt the rendered context however their injection
mechanism requires — render_context() is importable for exactly that purpose.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import unicodedata
from pathlib import Path
from urllib.parse import quote

from nametag.store import default_db_path


def resolve_db_path() -> Path:
    """The hook must read the same memory the tools act on: honor the same
    override the server honors. Divergence here means injecting one
    collection's identity into sessions running against another."""
    override = os.environ.get("NAMETAG_DB")
    return Path(override) if override else default_db_path()


def safe_name(value: str) -> str:
    """Defense in depth at the render boundary. Write-time validation strips
    control characters from names, but databases written before that validation
    existed — or written by anything else — may still carry them, and this
    output lands inside an agent's instructions. Names render single-line,
    printable-only, length-capped."""
    cleaned = "".join(
        " " if ch in "\n\r\t" else ch
        for ch in value
        if not unicodedata.category(ch).startswith("C") or ch in "\n\r\t"
    )
    cleaned = " ".join(cleaned.split())
    return cleaned[:60]


def load_collection(db: Path) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    """Open the collection read-only and return (core rows, census rows).

    Raises on any failure — callers treat failure as silence. The path is
    URI-encoded because '?' and '#' are meaningful in sqlite URIs."""
    conn = sqlite3.connect(f"file:{quote(str(db))}?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    try:
        core = conn.execute(
            "SELECT kind, to_self, name FROM nametags WHERE to_self IN ('self', 'owner')"
        ).fetchall()
        census = conn.execute(
            "SELECT kind, to_self, name FROM nametags"
            " WHERE to_self IS NULL OR to_self NOT IN ('self', 'owner')"
        ).fetchall()
    finally:
        conn.close()
    return core, census


def render_context(db: Path) -> str | None:
    """Render the orientation text for the collection at db, or None when
    there is nothing to inject (missing database, unreadable, or no identity
    rows — a collection that does not know its own name yet stays silent)."""
    if not db.exists():
        return None
    try:
        core, census_rows = load_collection(db)
    except Exception:
        return None

    by_relation = {r["to_self"]: {"kind": r["kind"], "name": r["name"]} for r in core}
    self_row = by_relation.get("self")
    owner_row = by_relation.get("owner")

    if not self_row and not owner_row:
        return None

    lines = ["## Identity (nametag — your persistent social memory)", ""]

    if self_row:
        if self_row["name"]:
            lines.append(f"You are {safe_name(self_row['name'])} (self, {self_row['kind']}).")
        else:
            lines.append(
                f"You are the unnamed self ({self_row['kind']}) — consider christening"
                " yourself with the name verb."
            )
    if owner_row:
        if owner_row["name"]:
            lines.append(f"Your owner is {safe_name(owner_row['name'])} ({owner_row['kind']}).")
        else:
            lines.append(
                f"Your owner is unnamed ({owner_row['kind']}) — consider christening them"
                " with the name verb."
            )

    # Census: who the collection holds beyond self and owner. Kin and familiar
    # lead; strangers are the default state and carry no annotation. Unnamed
    # blank tags are counted, not listed. The first eight named entries render
    # inline; overflow beyond them degrades to a count.
    named = []
    unnamed_count = 0
    for row in census_rows:
        if row["name"]:
            named.append((row["to_self"] or "stranger", row["name"], row["kind"]))
        else:
            unnamed_count += 1

    def _sort_key(item):
        rel, ent_name, _ = item
        order = {"kin": 0, "familiar": 1}.get(rel, 2)
        return (order, ent_name.lower())

    named.sort(key=_sort_key)

    census_bits = []
    for rel, ent_name, _kind in named[:8]:
        ent_name = safe_name(ent_name)
        if rel in ("kin", "familiar"):
            census_bits.append(f"{ent_name} ({rel})")
        else:
            census_bits.append(ent_name)
    overflow = len(named) - 8
    total = len(named) + unnamed_count

    if total == 0:
        lines.append("Your collection holds no acquaintances yet.")
    else:
        census_line = (
            f"Your collection holds {total} acquaintance{'s' if total != 1 else ''}"
            " besides your owner: "
        )
        if census_bits:
            census_line += ", ".join(census_bits)
            if overflow > 0:
                census_line += f", and {overflow} more"
        elif unnamed_count:
            census_line += "none named yet"
        if unnamed_count:
            census_line += f" (plus {unnamed_count} observed but unnamed)"
        census_line += "."
        lines.append(census_line)

    lines.append("")
    lines.append(
        "This is your first-person social memory: acquaintances persist across all your sessions "
        "on this machine. Use recall or lookup when you meet someone; observe freely."
    )

    return "\n".join(lines)


def main() -> None:
    # Consume stdin (hook event payload); content is not needed.
    try:
        sys.stdin.read()
    except Exception:
        pass

    event = sys.argv[1] if len(sys.argv) > 1 else "SessionStart"

    try:
        context = render_context(resolve_db_path())
    except Exception:
        context = None

    if context is None:
        print("{}")
        return

    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": context,
        }
    }))


if __name__ == "__main__":
    main()
