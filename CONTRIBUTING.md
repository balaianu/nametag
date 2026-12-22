# Contributing

Small project, high bar: the user of this system is an agent reading tool descriptions cold, so ambiguity anywhere is a product defect.

## The shape of a good change

- **Tests first when fixing bugs.** A failing test that demonstrates the defect, then the fix that turns it green. The suite is pytest: `python -m pytest tests/`.
- **Lint before committing.** `ruff check src tests` must pass; CI runs it.
- **Test data is invented.** Never use real people's names or handles in fixtures — Ada, Bob, Vesna, Talin and their kind are the population here.
- **The journal and provenance are load-bearing.** A change that weakens either is a design conversation, not a PR.

## What belongs here

The tool surface is the product. Verbs, provenance semantics, the trust ladder for identity attachment, removal with honest journaling — changes to these need rationale in the commit message, not just description. Convenience layers over the same queries are welcome to be small.

## What does not

Passive writes of any kind — nothing may ever write itself. Merge machinery is deliberately unbuilt (soft-merge with aliasing is designed; ask before starting it). Gossip ingestion between beings is out of scope for now.
