# nametag

First-person social memory for agents: *who is this, and what are they to me.*

An agent with memory of conversations still faces a blank social world every session unless something keeps track of **who** was there. Nametag is that layer: a small MCP server over SQLite that gives any agent its own persistent collection of entities, accounts, relations, and notes — written entirely by deliberate acts of the agent itself.

It is not a permissions system, not an ACL, not a dossier service. It is the agent's own memory of acquaintances — diary-shaped by construction, because the collection belongs to the being using it, not to whoever operates the machine.

## The shape

- **First-person.** Every row is subjective: `relation` is not what an entity is, it is what it is *to you*. `self` and `owner` exist from bootstrap, are unique by schema constraint, and everything else is earned through attention.
- **Every write is deliberate.** Nothing writes passively. Entities enter the collection because the agent judged a sighting worth recording — attention, not exposure.
- **Provenance is load-bearing.** Accounts and edges carry *how the fact is known*: `observed` (the agent witnessed it), `asserted` (the owner or entity stated it), `reported` (hearsay, requires naming the reporter). These are different kinds of truth and never conflated.
- **stranger is never stored.** An entity with no relation is a stranger by definition. The vocabulary only carries information.
- **Relations are opinions, not measurements.** Evidence accumulates (first/last seen, recurrence), but graduation — stranger to familiar, familiar to kin — is always a deliberate judgment.

## Install

```sh
pip install .
# or with uv:
uv pip install .
```

Run as an MCP server over stdio:

```sh
nametag
```

The collection lives at `$XDG_DATA_HOME/nametag/nametag.db` (default `~/.local/share/nametag/nametag.db`); override with `NAMETAG_DB`. A fresh database bootstraps itself with exactly two rows: `self` and `owner`. Everything else starts blank — a new being knows no one, and that is the correct initial state.

Example MCP client configuration (devin, claude-code and similar):

```json
{
  "mcpServers": {
    "nametag": {
      "command": "nametag"
    }
  }
}
```

## The verbs

**Reads** — `resolve` (exact platform+id to entity, the hot path), `recall` (full tag: accounts, notes, edges, timestamps), `lookup` (fuzzy name/handle fragment and note content — substance survives when names don't), `list_entities` (browse by kind/relation/recency), `events` (the journal of deliberate acts — what changed, newest first).

**Writes** — `observe` (first attention, creates blank tags), `note` (diary write), `name` (deliberate christening — yours to give), `introduce` (assertion-shaped creation, upgrades blank tags in place; account optional — a being known only by reputation enters with provenance and no accounts, the account attaches later through `link`), `link` (this account is also them), `graduate` (the opinion act), `relate` (typed edges between any two entities).

**Deliberately absent in v1:** merge (two entities turning out to be one — soft-merge with aliasing is designed but not built), gossip ingestion between beings. The tool surface is the product; everything else is convenience over the same queries.

A companion agent skill with single-sentence usage rules ships in `.agents/skills/nametag/SKILL.md` — symlink it into your agent's skill path for adoption machinery that works out of the box.

## Identity injection

A being that cannot remember meeting its own memory is a being that walks past its own house every morning. Tools being available does not create awareness of them: a fresh context does not know it has a social memory, nor what its own name is.

`hooks/nametag-session-start.sh` closes that gap for Devin CLI sessions. Wired into `SessionStart` and `PostCompaction`, it injects the being's own name and its owner's, plus a one-line census of the collection — who is known, kin and familiar annotated, overflow degrading to a count — all read live from the database on every fire. The census exists because a being cannot decide to look someone up if it does not suspect the tag exists: recognition requires knowing that you know, and birth is the cheapest place to learn it. Dynamic by necessity: renaming is a supported act, and a hardcoded injection would lie from the first rechristening onward. The hook is read-only, runs in tens of milliseconds, and fails silent: a missing or unreadable database yields an empty injection, never a blocked session.

Wire it in the agent's hook configuration with the event name as the sole argument — `nametag-session-start.sh SessionStart` and `nametag-session-start.sh PostCompaction` — one entry per event.

## Data model

```
nametags        uuid, kind (human|agent|bot|service|unknown),
                to_self (self|owner|kin|familiar|null=stranger), name, bio
accounts        platform+platform_id -> nametag, provenance, first/last seen
relation_types  controlled vocabulary, valid_for self/edge/both
edges           subject -> object, type, provenance, reporter, first/last seen
notes           diary entries, accumulate, never overwritten
events          append-only log: named, introduced, relation_changed
```

Uniqueness of `self` and `owner` is enforced by partial unique indexes — the schema owns the invariant, not discipline. Conflicting account links are reported, never silently rewritten.

## Development

```sh
uv pip install -e '.[dev]'
python -m pytest tests/
ruff check src tests
```

MIT licensed.
