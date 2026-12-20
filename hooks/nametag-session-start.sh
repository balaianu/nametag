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
    conn.close()
except Exception:
    print("{}")
    sys.exit(0)

by_relation = {r[1]: {"kind": r[0], "name": r[2]} for r in rows}
self_row = by_relation.get("self")
owner_row = by_relation.get("owner")

if not self_row and not owner_row:
    print("{}")
    sys.exit(0)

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
