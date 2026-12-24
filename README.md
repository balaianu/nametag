# nametag

First-person social memory for agents: *who is this, and what are they to me.*

[![Tests](https://github.com/balaianu/nametag/actions/workflows/tests.yml/badge.svg)](https://github.com/balaianu/nametag/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Version](https://img.shields.io/github/v/release/balaianu/nametag?color=green)](https://github.com/balaianu/nametag/releases)
[![Python](https://img.shields.io/badge/python-3.10%2B-green.svg)](https://www.python.org/)
[![Buy Me A Coffee](https://img.shields.io/badge/☕-Buy%20Me%20A%20Coffee-yellow)](https://buymeacoffee.com/balaianu)

## Quick start

```sh
uv tool install git+https://github.com/balaianu/nametag
```

Wire the MCP server into your agent (exact config per agent below), then wire the session hook so every session starts knowing the memory exists. Check the install:

```sh
nametag doctor
```

`doctor` exits zero only when the collection opens, passes integrity, carries the current schema, sits owner-only on disk, and has no unrepaired forks. Run it after install, after upgrades, and whenever anything feels off.

Upgrading, backing up, removing:

```sh
uv tool upgrade nametag                            # upgrade — then restart all agent sessions
sqlite3 ~/.local/share/nametag/nametag.db ".backup ~/nametag-backup.db"   # backup
uv tool uninstall nametag                          # removes the tooling, never the collection
```

Restart every agent session after upgrading: an open server keeps running the old code, and cannot see rows written in shapes only the new code understands until it restarts. The collection path varies by platform — the table below has all three.

Back up with sqlite's own `.backup` as above, not a plain file copy: the database runs in WAL mode, and copying the main file can miss recent writes still in the sidecar journal — `.backup` never does. Restore by copying back. The collection is plain SQLite, **unencrypted** — its protection is owner-only file permissions and the machine's own account boundary, so treat it as private material. If you ever need it gone, deleting the file is the whole operation — and `forget_entity` inside it handles single people.

One naming note: the PyPI package called `nametag` is a different, unrelated project. Install from the git URL as above, not from PyPI.

## What it is

An agent with memory of conversations still faces a blank social world every session unless something keeps track of **who** was there. Nametag is that layer: a small MCP server over SQLite that gives any agent its own persistent collection of entities, accounts, relations, and notes — written entirely by deliberate acts of the agent itself.

It is not a permissions system, not an ACL, not a dossier service. It is the agent's own memory of acquaintances — diary-shaped by construction, because the collection belongs to the being using it, not to whoever operates the machine.

- **First-person.** Every row is subjective: `relation` is not what an entity is, it is what it is *to you*. `self` and `owner` exist from bootstrap, are unique by schema constraint, and everything else is earned through attention.
- **Every write is deliberate.** Nothing writes passively. Entities enter the collection because the agent judged a sighting worth recording — attention, not exposure.
- **Provenance is load-bearing.** Entities, accounts and edges carry *how the fact is known*: `observed` (the agent witnessed it), `asserted` (the owner or entity stated it), `reported` (hearsay, requires naming the reporter). These are different kinds of truth and never conflated — and provenance only ever strengthens: witnessing outranks assertion outranks hearsay, everywhere, and the journal records each strengthening with what it replaced.
- **stranger is never stored.** An entity with no relation is a stranger by definition. The vocabulary only carries information.
- **Relations are opinions, not measurements.** Evidence accumulates (first/last seen, recurrence), but graduation — stranger to familiar, familiar to kin — is always a deliberate judgment.
- **Anything can be undone.** Wrong links, wrong edges, notes that should never have been written, people who ask to be forgotten — all correctable, all journaled as acts without the removed content.

## What a session looks like

The agent meets a handle, the reputation arrives, the tag fills in — output pasted from an actual run, abbreviated:

```
observe("github", "andra-dev")   →
{"uuid": "654f53fa-…", "kind": "unknown", "relation": "stranger", "created": true}
```

```
introduce("Andra", "human", platform="github", platform_id="andra-dev")   →
{"uuid": "654f53fa-…", "kind": "human", "name": "Andra", "upgraded": true}
```

Same uuid — the blank tag upgrades in place, no fork. Notes and graduation accumulate; then, in any later session:

```
recall("Andra")   →
{
  "uuid": "654f53fa-…",
  "kind": "human",
  "relation": "familiar",
  "name": "Andra",
  "accounts": [{"platform": "github", "platform_id": "andra-dev", "provenance": "observed"}],
  "notes": [{"text": "Maintains the build tooling; answers fast, reviews carefully."}],
  "notes_total": 1
}
```

## Install

The quick-start line above is the whole install — `pipx` works the same way (`pipx install git+https://github.com/balaianu/nametag`). Installing as a tool, rather than into a project venv, is not a preference, it is load-bearing: both entry points — the server and the injection hook — must land on your `PATH` for the hook wiring to resolve them. From a clone, `uv tool install .` or `pipx install .` does the same thing.

This provides two commands:

- `nametag` — the MCP server, speaking stdio (`nametag --help`, `nametag --version`, `nametag doctor`)
- `nametag-inject` — the identity injection hook (see below)

The collection lives in the platform-conventional location, created on first use:

| Platform | Path |
|---|---|
| Linux | `$XDG_DATA_HOME/nametag/nametag.db` (default `~/.local/share/nametag/nametag.db`) |
| macOS | `~/Library/Application Support/nametag/nametag.db` |
| Windows | `%APPDATA%\nametag\nametag.db` |

Override with the `NAMETAG_DB` environment variable (`~` expands). A fresh database bootstraps itself with exactly two rows: `self` and `owner`. Everything else starts blank — a new being knows no one, and that is the correct initial state. On POSIX systems the file and — when it is the dedicated `nametag` directory — its directory are set owner-only; the file is hardened the moment it exists, before any content lands in it. On Windows the profile tree's ACLs already scope both to the user.

## Wiring your agent

### The MCP server

**Claude Code:**

```sh
claude mcp add nametag -- nametag
```

**Devin** — in `~/.config/devin/config.json`, or the project equivalent:

```json
{
  "mcpServers": {
    "nametag": {
      "command": "nametag"
    }
  }
}
```

Other MCP-capable agents take the same shape in their own configuration section. If your agent needs an explicit interpreter rather than a `PATH` lookup, use `python` as the command with `args: ["-m", "nametag.server"]`.

### Identity injection

A being that cannot remember meeting its own memory walks past its own house every morning. Tools being available does not create awareness of them: a fresh context does not know it has a social memory, nor what its own name is.

`nametag-inject` closes that gap. Wired into the agent's session hooks, it injects the being's own name and its owner's, plus a one-line census of the collection — all read live from the database on every fire, because renaming is a supported act and a hardcoded injection would lie from the first rechristening onward. The census exists because a being cannot decide to look someone up if it does not suspect the tag exists: recognition requires knowing that you know, and birth is the cheapest place to learn it.

The census renders **kin and familiar names inside quotation marks, under an explicit data-not-instructions label; strangers are counted, never named.** Names are text other people chose, and this output lands inside an agent's instructions — bare prose there is instruction-shaped. Quoting narrows the injection surface; it does not eliminate it — the model reading the context remains the last line of defense, which is one reason the memory is first-person rather than a command channel. The hook is read-only, runs in tens of milliseconds, never blocks a session, and fails silent: a missing or unreadable database yields an empty injection. One honest filesystem caveat: a WAL-mode database creates transient `-shm`/`-wal` sidecars when opened even for reading — sqlite's operational artifacts, not data writes — so on a fully read-only directory the hook cannot open the collection and degrades to silence, which is the correct outcome there.

**Devin** — tested on the CLI and Desktop hook shape. `PostCompaction` output is honored in Devin, so both entries carry the injection:

```json
{
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "command": "nametag-inject SessionStart", "timeout": 10}]}
    ],
    "PostCompaction": [
      {"hooks": [{"type": "command", "command": "nametag-inject PostCompaction", "timeout": 10}]}
    ]
  }
}
```

**Claude Code** — in `~/.claude/settings.json`. Claude Code discards `PostCompact` output, so compaction coverage comes from `SessionStart` itself, whose source matcher includes `compact`:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "^(startup|resume|clear|compact|fork)$",
        "hooks": [{"type": "command", "command": "nametag-inject SessionStart", "timeout": 10}]
      }
    ]
  }
}
```

For hook systems that invoke shell scripts, `hooks/nametag-session-start.sh` is a POSIX shim over the same module that adds a wall-clock timeout as defense in depth. For agents whose injection mechanism speaks a different shape, `nametag.inject.render_context()` is importable — the orientation text is the product; the JSON envelope is one transport.

## The verbs

**Reads** — `resolve` (exact platform+id to entity, the hot path), `recall` (the full tag: accounts, notes, edges, provenance and reporter chains, timestamps; notes cap at fifty with the total visible), `lookup` (fuzzy search ranked — exact names lead, direct matches follow, note-only hits tail), `list_entities` (browse by kind/relation/recency), `events` (the journal of deliberate acts, newest first).

**Writes** — `observe` (first attention, creates blank tags), `note` (diary write — accumulates, never overwritten), `name` (christening — yours to give; shared names are legitimate and reported as `same_name`), `describe` (the current one-paragraph sketch — replaces, because present tense), `introduce` (assertion-shaped creation, upgrades blank tags in place), `link` (this account is also them — the only way accounts attach to self, owner, kin or familiar), `graduate` (the opinion act), `relate` (typed edges between any two entities).

**Removal** — `unlink` (this account is not them), `unrelate` (this relation does not hold), `forget_note` (this should never have been written), `forget_entity` (this person asked to be forgotten — total within the collection). All four are journaled without the removed content, annotated destructive so clients can gate them, and `forget_entity` accepts a uuid only, because the one act with no way back admits no ambiguity. Honest limits: notes on *other* entities that mention the person stay (they are those entities' own history), and backups or already-copied files are outside the collection's reach. sqlite overwrites freed pages (`secure_delete`) and forgettings end in a best-effort truncating checkpoint, but residue in files copied before the forgetting is physics, not a bug.

One backup deserves naming: migrations copy the database beside itself before the first migration write, as `nametag.db.pre-migration-<timestamp>` next to the collection. Schema copies are never rotated or deleted by the tooling — they are the only pre-migration state in existence — and case repairs keep at most one `.pre-casefix-<timestamp>` copy. The unusual prefix is deliberate: nothing the tooling writes or deletes ever matches a backup file you named yourself. These copies are frozen before any forgetting that happens after them — if you forget someone and want the forgetting total, `forget_entity` returns the backup paths it can see, and deleting those copies is your call to make, not the collection's.

### The trust ladder for identity attachment

`introduce` carrying an account and the exact name of an accountless entity attaches the account in place — the reputation gains a face, and no second row is forked. But the claim of sameness in a name equality is exactly as strong as the provenance carrying it, so attachment walks a ladder:

- **self and owner never attach through `introduce`** — accounts for the frame of reference itself attach only through explicit `link`.
- **kin and familiar never attach by name either** — `asserted` is the default provenance and covers any stranger naming themselves; the trusted circle gains accounts the deliberate way.
- **`reported` never moves identity** — hearsay is a third party's claim and cannot glue an account to a being.
- **ambiguity is an error, never a pick** — several accountless matches, or a match sharing its name with account-carrying rows, produce an error naming the candidates and the remedy (`link` if it is the same being, a distinguishable name if not).

What remains is the feature's heart: a single stranger row, asserted or observed — reputation first, face later, no forks.

**Deliberately absent:** merge (two entities turning out to be one — soft-merge with aliasing is designed but not built), gossip ingestion between beings. The tool surface is the product; everything else is convenience over the same queries.

A companion agent skill with single-sentence usage rules ships in `.agents/skills/nametag/SKILL.md` — symlink it into your agent's skill path for adoption machinery that works out of the box.

## Data model

```
nametags        uuid, kind (human|agent|bot|service|unknown),
                to_self (self|owner|kin|familiar|null=stranger), name, bio,
                provenance, reporter  (how the entity itself is known)
accounts        platform+platform_id -> nametag, provenance, reporter, first/last seen
relation_types  controlled vocabulary, valid_for self/edge/both
edges           subject -> object, type, provenance, reporter, first/last seen
notes           diary entries, accumulate, never overwritten
events          journal of deliberate acts — append-only, with one exception:
                forgetting redacts the forgotten entity's names and handles
                inside its own events (acts, times and uuids survive)
```

## Invariants the implementation owns

- **Schema-level uniqueness** of `self` and `owner` through partial unique indexes — the schema owns the invariant, not discipline. Conflicting account links are reported, never silently rewritten.
- **Atomic writes.** Multi-statement writes run inside transactions: a failure mid-write rolls the partial mutation back completely, so no later unrelated commit can resurrect half an act.
- **Write-boundary validation.** Names, handles, and ids are stripped of control characters and length-capped at write time, because they are interpolated into agent context by the injection hook. Quotation marks are *stored* as given — they are characters people legitimately use — and neutralized at render instead, where the injection strips them before quoting what remains. Empty input is rejected, and `self`/`owner` are reserved literals that can never be ordinary names. The render-time sanitization runs regardless of what wrote the row, because databases written before validation existed — or by anything else — still reach the injection.
- **Provenance only strengthens, everywhere.** `observed` outranks `asserted` outranks `reported` on entities, accounts and edges alike; strengthening journals what it replaced, and once a claim outgrows hearsay the reporter clears — witnessed truth no longer stands on who said it. `reported` requires naming the reporter, and `recall` surfaces reporters resolved, so the chain of custody is readable without a second round-trip.
- **The journal is honest and complete for semantic writes.** Every act that creates or mutates semantic content is journaled — pure recurrence thickening is evidence, not a new fact, and stays silent. Removal acts journal without the removed content.
- **Symmetric facts are one row.** `kin`, `friend`, `peer`, `co_present` edges are canonicalized at write time regardless of endpoint order; directional types (`owns`, `serves`) keep their direction because the direction is the fact.
- **Platform identity is case-insensitive in fact.** Platforms store lowercase and both reads and writes normalize — case never forks one account into two rows. Platform ids keep their case, because platforms differ on whether it matters. Existing collections migrate at open; collisions across entities surface in the journal and in `nametag doctor`, repairable through `unlink` by account uuid. Before the first migration write, an owner-only copy of the database is saved beside it.
- **Domain errors are protocol-correct.** Anticipated failures (unknown entity, validation rejections, conflicts, ambiguous identity) arrive as `is_error=true` results carrying the full corrective message; unexpected crashes surface generically. The two are different kinds of failure and the caller can tell them apart.

## Platform support

The server is pure python over SQLite — it runs anywhere python 3.10+ runs, and CI covers Linux, macOS, and Windows. The injection module is likewise platform-neutral. The only POSIX-only artifact in the repo is the optional bash shim, a convenience for hook systems that invoke shell scripts; nothing requires it.

## Development

```sh
uv pip install -e '.[dev]'
python -m pytest tests/
ruff check src tests
```

MIT licensed. If this spared you a second first meeting: [buy me a coffee](https://buymeacoffee.com/balaianu).
