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
# The database is opened read-only. The hook performs no writes, no bootstrap,
# no migrations — orientation is a read, never an act.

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

xdg = os.environ.get("XDG_DATA_HOME")
base = Path(xdg) if xdg else Path.home() / ".local" / "share"
db = base / "nametag" / "nametag.db"

if not db.exists():
    print("{}")
    sys.exit(0)

try:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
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
# not listed. Beyond eight named entries the line degrades to a count.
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
        lines.append(f"You are {self_row['name']} (self, {self_row['kind']}).")
    else:
        lines.append(f"You are the unnamed self ({self_row['kind']}) — consider christening yourself with the name verb.")
if owner_row:
    if owner_row["name"]:
        lines.append(f"Your owner is {owner_row['name']} ({owner_row['kind']}).")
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
