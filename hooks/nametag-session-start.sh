#!/usr/bin/env bash
# nametag SessionStart / PostCompaction hook for Devin CLI
#
# Injects the being's identity — its own name and its owner's — into a fresh
# context, so identity survives session boundaries and context compaction.
# The names are read live from the collection database on every fire:
# renaming is a supported act, and a hardcoded injection would lie from the
# first rechristening onward.
#
# Wiring (machine-local, in devin config.json hooks):
#   SessionStart:    this-script SessionStart
#   PostCompaction:  this-script PostCompaction
#
# stdin:  hook event JSON (consumed, unused)
# stdout: JSON with hookSpecificOutput.additionalContext, or {} when there is
#         nothing to inject. Must never block a session: any failure exits 0.
#
# The database is opened read-only: no writes, no bootstrap, no migrations —
# orientation is a read, never an act. (WAL-mode databases create transient
# -shm/-wal sidecars on open even for readers; those are sqlite's operational
# artifacts, not data writes, and on a read-only directory the hook correctly
# degrades to silence.)

set -euo pipefail

# Consume stdin (hook event payload); content is not needed.
input=$(cat)

EVENT="${1:-SessionStart}"

timeout 5 python3 - "$EVENT" <<'PYEOF' || echo '{}'
import json
import os
import sqlite3
import sys
from pathlib import Path

event = sys.argv[1] if len(sys.argv) > 1 else "SessionStart"

# The hook must read the same memory the tools act on: honor the same
# override the server honors. Divergence here means injecting one collection's
# identity into sessions running against another.
override = os.environ.get("NAMETAG_DB")
if override:
    db = Path(override)
else:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    db = base / "nametag" / "nametag.db"

if not db.exists():
    print("{}")
    sys.exit(0)

def safe_name(value):
    """Defense in depth at the render boundary. Write-time validation strips
    control characters from names, but databases written before that validation
    existed — or written by anything else — may still carry them, and this
    output lands inside an agent's instructions. Names render single-line,
    printable-only, length-capped."""
    import unicodedata
    cleaned = "".join(
        " " if ch in "\n\r\t" else ch
        for ch in value
        if not unicodedata.category(ch).startswith("C") or ch in "\n\r\t"
    )
    cleaned = " ".join(cleaned.split())
    return cleaned[:60]


try:
    # URI-encode the path: '?' and '#' are meaningful in sqlite URIs.
    from urllib.parse import quote
    conn = sqlite3.connect(f"file:{quote(str(db))}?mode=ro", uri=True, timeout=2)
    rows = conn.execute(
        "SELECT kind, to_self, name FROM nametags WHERE to_self IN ('self', 'owner')"
    ).fetchall()
except Exception:
    print("{}")
    sys.exit(0)

by_relation = {r[1]: {"kind": r[0], "name": r[2]} for r in rows}
self_row = by_relation.get("self")
owner_row = by_relation.get("owner")

if not self_row and not owner_row:
    print("{}")
    sys.exit(0)

# Census: who the collection holds beyond self and owner. The invisibility
# problem — a being cannot decide to look someone up if it does not suspect
# the tag exists — is cheapest to solve at birth, while the collection is
# small enough to hold in one line. Kin and familiar lead; strangers are
# the default state and carry no annotation. Unnamed blank tags are counted,
# not listed. The first eight named entries render inline; overflow beyond
# them degrades to a count.
try:
    census_rows = conn.execute(
        "SELECT kind, to_self, name FROM nametags"
        " WHERE to_self IS NULL OR to_self NOT IN ('self', 'owner')"
    ).fetchall()
except Exception:
    census_rows = []

conn.close()

lines = ["## Identity (nametag — your persistent social memory)", ""]

if self_row:
    if self_row["name"]:
        lines.append(f"You are {safe_name(self_row['name'])} (self, {self_row['kind']}).")
    else:
        lines.append(f"You are the unnamed self ({self_row['kind']}) — consider christening yourself with the name verb.")
if owner_row:
    if owner_row["name"]:
        lines.append(f"Your owner is {safe_name(owner_row['name'])} ({owner_row['kind']}).")
    else:
        lines.append(f"Your owner is unnamed ({owner_row['kind']}) — consider christening them with the name verb.")

named = []
unnamed_count = 0
for kind, to_self, ent_name in census_rows:
    if ent_name:
        named.append((to_self or "stranger", ent_name, kind))
    else:
        unnamed_count += 1

def _sort_key(item):
    rel, ent_name, _ = item
    order = {"kin": 0, "familiar": 1}.get(rel, 2)
    return (order, ent_name.lower())

named.sort(key=_sort_key)

census_bits = []
for rel, ent_name, kind in named[:8]:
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
    census_line = f"Your collection holds {total} acquaintance{'s' if total != 1 else ''} besides your owner: "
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

context = "\n".join(lines)
print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": event,
        "additionalContext": context,
    }
}))
PYEOF
