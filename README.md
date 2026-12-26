# XAO Governance Reader

![Scanning the XAO DAO](assets/xao-scan.gif)

A read-only companion skill that reads XAO DAO governance
from the XRPL EVM sidechain: the proposal index, vote-event
tallies for each proposal, and a receipt for your own vote.

One DAO. Public data. No keys.

## What it does

- `proposals` — list the DAO's proposal contracts, newest
  first, with vote counts and total weight per contract.
- `tally <contract>` — one proposal: vote count, weight per
  support value, first and last vote times, the proposal ID.
- `verify <sidechain-address> <contract>` — check the votes
  recorded for one supplied sidechain address. Ownership of
  a supplied address is reported as unverified. A classic
  XRPL address returns `mapping-unavailable`: votes are
  recorded under platform-side addresses, and no
  authoritative mapping source exists.
- `watch` — report proposal contracts that are new since
  the last run.

## What it never does

- It holds no keys, signs nothing, and sends no
  transactions. It reads a public explorer API.
- It covers XAO DAO only.
- It never lists or identifies voters. Tallies are
  aggregates. The one identity-shaped answer is `verify`,
  for an address the user supplies about their own vote.

## Honest labels

- Support value 0 reads as YES. That is a documented
  inference from observed evidence, stated in every output
  next to the raw value. Every other support value is
  reported as unknown.
- Event totals are event totals. This tool does not
  declare a proposal open, passing, or final. Those claims
  need an authoritative state query, which this version
  does not make.

## Run it

Python 3, standard library only. Nothing to install.

```
python3 xao_reader.py proposals
python3 xao_reader.py tally 0xF303A62400DfA0d1e3F6e678a6Fb7D9a9c7dCA0C
python3 xao_reader.py verify 0xYourSidechainAddress 0xF303A62400DfA0d1e3F6e678a6Fb7D9a9c7dCA0C
python3 xao_reader.py watch
```

Output is JSON, with one plain summary line.

## Files

- `SPEC.md` — the specification (v0.2).
- `SKILL.md` — the playbook an agent follows to use it.
- `xao_reader.py` — the CLI.
- `config.json` — chain, contracts, and event configuration.
- `tests/` — the test suite, including the golden aggregate
  (proposal #74: 24 votes, 45,993 total weight).
- `DISTRIBUTION.md` — what ships, what stays private, and why.

## Status

Version 0.4.1. Cleared under independent review: all seven
audit findings closed, 93 of 93 tests passing. Published
from a clean history; the development repository remains
private. License: MIT — see LICENSE.

Maintenance in 0.4.1 (2026-12-25, prompted by an external
SkillSpector scan): the watch state write is hardened —
the state path is validated (existing parent directory, no
directory or symlink target) and the temporary file is
created unpredictably in the same directory before the
atomic replace. The shipped fixture is documented as the
inert, synthetic test data it is (fixtures/README.md). No
behavior or state-format change.

## Credit

Built by Building it Higher. A companion to the XRPL Muse
skill — its maintainer profile is on
[HOL Guard](https://hol.org/guard/extensions/command.xrpl-muse-skill).
A maintainer profile is not a security certification or an
official endorsement.
