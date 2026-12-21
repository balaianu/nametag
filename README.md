# nametag

First-person social memory for agents: *who is this, and what are they to me.*

An agent with memory of conversations still faces a blank social world every session unless something keeps track of **who** was there. Nametag is that layer: a small MCP server over SQLite that gives any agent its own persistent collection of entities, accounts, relations, and notes — written entirely by deliberate acts of the agent itself.

It is not a permissions system, not an ACL, not a dossier service. It is the agent's own memory of acquaintances — diary-shaped by construction, because the collection belongs to the being using it, not to whoever operates the machine.

[![Tests](https://github.com/balaianu/nametag/actions/workflows/tests.yml/badge.svg)](https://github.com/balaianu/nametag/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Version](https://img.shields.io/github/v/release/balaianu/nametag?color=green)](https://github.com/balaianu/nametag/releases)
[![Python](https://img.shields.io/badge/python-3.10%2B-green.svg)](https://www.python.org/)
[![Buy Me A Coffee](https://img.shields.io/badge/☕-Buy%20Me%20A%20Coffee-yellow)](https://buymeacoffee.com/balaianu)

---

## The shape

- **First-person.** Every row is subjective: `relation` is not what an entity is, it is what it is *to you*. `self` and `owner` exist from bootstrap, are unique by schema constraint, and everything else is earned through attention.
- **Every write is deliberate.** Nothing writes passively. Entities enter the collection because the agent judged a sighting worth recording — attention, not exposure.
- **Provenance is load-bearing.** Accounts and edges carry *how the fact is known*: `observed` (the agent witnessed it), `asserted` (the owner or entity stated it), `reported` (hearsay, requires naming the reporter). These are different kinds of truth and never conflated.
- **stranger is never stored.** An entity with no relation is a stranger by definition. The vocabulary only carries information.
- **Relations are opinions, not measurements.** Evidence accumulates (first/last seen, recurrence), but graduation — stranger to familiar, familiar to kin — is always a deliberate judgment.

## Install

One line, any OS — no installer script needed, because the tooling already is one:

```sh
uv tool install git+https://github.com/balaianu/nametag
# or with pipx:
pipx install git+https://github.com/balaianu/nametag
```

Installing as a tool (rather than into a project venv) is not a preference, it is load-bearing: both entry points — the server and the injection hook — must land on your `PATH` for the hook wiring to resolve them. From a clone, `uv tool install .` or `pipx install .` does the same thing.

This provides two commands:

- `nametag` — the MCP server, speaking stdio
- `nametag-inject` — the identity injection hook (see below)

The collection lives in the platform-conventional location, created on first use:

| Platform | Path |
|---|---|
| Linux | `$XDG_DATA_HOME/nametag/nametag.db` (default `~/.local/share/nametag/nametag.db`) |
| macOS | `~/Library/Application Support/nametag/nametag.db` |
| Windows | `%APPDATA%\nametag\nametag.db` |

Override with the `NAMETAG_DB` environment variable. A fresh database bootstraps itself with exactly two rows: `self` and `owner`. Everything else starts blank — a new being knows no one, and that is the correct initial state. The file and its directory are hardened owner-only at every open on POSIX systems; on Windows the profile tree's ACLs already scope them to the user.

## Wiring your agent

Any MCP-capable agent can use nametag. The server configuration is the same everywhere:

```json
{
  "mcpServers": {
    "nametag": {
      "command": "nametag"
    }
  }
}
```

Where that JSON lives depends on the agent — `mcpServers` in the devin or claude-code configuration, the equivalent section elsewhere. If your agent needs an explicit interpreter rather than a `PATH` lookup, use `python` as the command with `args: ["-m", "nametag.server"]`.

The verbs are only half the experience, though — see *Identity injection* below for the piece that makes a fresh session aware its social memory exists.

## The verbs

**Reads** — `resolve` (exact platform+id to entity, the hot path), `recall` (full tag: accounts, notes, edges, timestamps), `lookup` (fuzzy name/handle fragment and note content — substance survives when names don't), `list_entities` (browse by kind/relation/recency), `events` (the journal of deliberate acts — what changed, newest first).

**Writes** — `observe` (first attention, creates blank tags), `note` (diary write), `name` (deliberate christening — yours to give), `introduce` (assertion-shaped creation, upgrades blank tags in place; account optional — a being known only by reputation enters with provenance and no accounts, the account attaches later through `link`), `link` (this account is also them), `graduate` (the opinion act), `relate` (typed edges between any two entities).

**Deliberately absent in v1:** merge (two entities turning out to be one — soft-merge with aliasing is designed but not built), gossip ingestion between beings. The tool surface is the product; everything else is convenience over the same queries.

A companion agent skill with single-sentence usage rules ships in `.agents/skills/nametag/SKILL.md` — symlink it into your agent's skill path for adoption machinery that works out of the box.

## Identity injection

A being that cannot remember meeting its own memory is a being that walks past its own house every morning. Tools being available does not create awareness of them: a fresh context does not know it has a social memory, nor what its own name is.

`nametag-inject` closes that gap. Wired into the agent's session-start hook, it injects the being's own name and its owner's, plus a one-line census of the collection — who is known, kin and familiar annotated, overflow degrading to a count — all read live from the database on every fire. The census exists because a being cannot decide to look someone up if it does not suspect the tag exists: recognition requires knowing that you know, and birth is the cheapest place to learn it. Dynamic by necessity: renaming is a supported act, and a hardcoded injection would lie from the first rechristening onward. The hook is read-only, runs in tens of milliseconds, and fails silent: a missing or unreadable database yields an empty injection, never a blocked session. One honest filesystem caveat: a WAL-mode database creates transient `-shm`/`-wal` sidecars when opened even for reading — sqlite's operational artifacts, not data writes — so on a fully read-only directory the hook cannot open the collection and degrades to silence, which is the correct outcome there.

The injector is a platform-neutral python module — same invocation on every OS:

```sh
nametag-inject SessionStart        # console script
python -m nametag.inject SessionStart   # equivalent
```

It consumes the hook event JSON on stdin and prints the injection in the `hookSpecificOutput.additionalContext` shape that devin and claude-code speak; the event name is the sole argument. Wire one entry per event your agent supports — `SessionStart`, `PostCompaction` or their equivalents. Example devin hook configuration:

```json
{
  "hooks": {
    "SessionStart": [{"command": "nametag-inject SessionStart"}],
    "PostCompaction": [{"command": "nametag-inject PostCompaction"}]
  }
}
```

(Shape simplified — consult your agent's own hook documentation for exact placement.) For hook systems that invoke shell scripts, `hooks/nametag-session-start.sh` is a POSIX shim over the same module that adds a wall-clock timeout as defense in depth. For agents whose injection mechanism speaks a different shape, `nametag.inject.render_context()` is importable — the orientation text is the product; the JSON envelope is just one transport.

## Data model

```
nametags        uuid, kind (human|agent|bot|service|unknown),
                to_self (self|owner|kin|familiar|null=stranger), name, bio
accounts        platform+platform_id -> nametag, provenance, first/last seen
relation_types  controlled vocabulary, valid_for self/edge/both
edges           subject -> object, type, provenance, reporter, first/last seen
notes           diary entries, accumulate, never overwritten
events          append-only journal: observed, introduced, named, noted,
                linked, related, relation_changed
```

## Invariants the implementation owns

- **Schema-level uniqueness** of `self` and `owner` through partial unique indexes — the schema owns the invariant, not discipline. Conflicting account links are reported, never silently rewritten.
- **Atomic writes.** Multi-statement writes run inside transactions: a failure mid-write rolls the partial mutation back completely, so no later unrelated commit can resurrect half an act.
- **Write-boundary validation.** Names, handles, and ids are stripped of control characters and length-capped at write time — they are interpolated into agent context by the injection hook, so the write boundary is the one chokepoint that matters. Empty input is rejected, and `self`/`owner` are reserved literals that can never be ordinary names (an entity so named would be permanently shadowed). The hook additionally re-sanitizes at render time, because databases written before validation existed — or by anything else — still reach the injection.
- **Provenance only strengthens.** `observed` outranks `asserted` outranks `reported`: a re-introduction may raise hearsay to witnessing, never the reverse. `reported` provenance requires naming the reporter on accounts exactly as it always has on edges.
- **The journal is honest and complete for semantic writes.** Every act that creates or mutates semantic content is journaled — pure recurrence thickening (a repeated sighting, an already-known edge) is evidence, not a new fact, and stays silent. Re-introduction events record what storage *kept*, with rejected inputs preserved as evidence of what was claimed.
- **Symmetric facts are one row.** `kin`, `friend`, `peer`, `co_present` edges are canonicalized at write time regardless of endpoint order; directional types (`owns`, `serves`) keep their direction because the direction is the fact.
- **Owner-only storage.** The collection is private material by nature: the database directory and file are hardened to `0700`/`0600` at every open.
- **Domain errors are protocol-correct.** Anticipated failures (unknown entity, validation rejections, conflicts) arrive as `is_error=true` results carrying the full corrective message; unexpected crashes surface generically. The two are different kinds of failure and the caller can tell them apart.

## Platform support

The server is pure python over SQLite — it runs anywhere python 3.10+ runs, and CI covers Linux, macOS, and Windows. The injection module is likewise platform-neutral. The only POSIX-only artifact in the repo is the optional bash shim, a convenience for hook systems that invoke shell scripts; nothing requires it.

## Development

```sh
uv pip install -e '.[dev]'
python -m pytest tests/
ruff check src tests
```

MIT licensed.
