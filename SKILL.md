# XAO Governance Reader — Skill

Read XAO DAO governance state from the XRPL EVM
sidechain: the proposal index, the VoteCast event
totals for a proposal, and a check of the votes
recorded under one supplied sidechain address. A
companion to the XRPL Muse skill. A separate skill;
it does not extend that skill. Governed by SPEC.md in
this directory.

The tool is `xao_reader.py` in this directory. It uses
the Python standard library only. Run it as
`python3 xao_reader.py <command>`.

## Operating rules (boundaries, SPEC.md section 2)

- **Read-only.** The tool holds no keys, signs nothing,
  and sends no transactions. It reads a public explorer
  API and a public chain RPC (one chain ID check), and
  writes only its own local watch state file. Never
  work around this: if a task seems to need a signature
  or a transaction, stop and say so.
- **XAO-only, enforced.** `tally` and `verify` admit a
  contract only after it validates against the chain
  ID, the creator's enumeration, and the approved
  implementation. A contract outside the validated set
  is refused. Do not point the tool at another DAO or
  another chain and call the output governance data.
- **Never list or identify voters.** No command lists
  who voted, and you must not build such a list from
  the output or the raw events. Aggregate counts and
  weights are public output; voter identities are not.
  The one exception is `verify`, which answers for
  exactly one sidechain address that the user supplies.
  Never identify a voter by matching a weight to a
  person: a weight is not an identity.
- **Public sources only.** No account, no login, no
  credential is involved. If a source asks for one,
  stop.

## Commands

Output convention: on success the tool prints one JSON
object to stdout and one plain summary line to stderr.
On failure it prints a structured error object to
stderr and exits 1. Present the JSON facts; the summary
line is a convenience, not the record.

- `proposals` — the proposal index. Lists the
  validated proposal contracts, newest first, each
  with its creation time, proposal UUID, vote count,
  event total weight, last vote time, and the
  observed block range of its read. Note: this is the chain index
  count. The DAO app may list a different number of
  proposals; the two counts are distinct, and some
  created contracts have no votes. Do not present the
  chain count as the app's proposal count. A full run
  reads logs for every contract and takes about a
  minute.
- `tally <contract>` — one admitted proposal: vote
  count, weight per support value with labels, first
  and last vote times, the proposal UUID, and the
  observed block range of the read. The totals are **event
  totals**: sums of the VoteCast events read. They do
  not establish that a proposal is open, passing, or
  final. The tool has no authoritative state query;
  reserve status and outcome language for one.
- `verify <address> <contract>` — the recorded-vote
  check. See "Verify and the address mapping" below;
  it decides what each answer means.
- `watch` — compares the validated contract set with
  the local state file, prints the new contracts, and
  updates the state. State file: `--state <path>`,
  else `$XAO_READER_STATE`, else `watch-state.json`
  beside the script. On the first run every existing
  contract reports as new; after that, only genuinely
  new contracts report. An unchanged set still prints
  its JSON and summary, with a new count of zero. The
  state file is written only after a fully validated
  enumeration; a failed read leaves it untouched.

## Support labels (read this before quoting a tally)

Only support 0 carries a label: YES. **That mapping is
a labelled inference, not a documented fact.**
Evidence: on proposal #74, the 24 events with support
0 sum to exactly 45,993, the quorum figure the DAO app
displays. No other support value has evidence behind a
label, so every other value is reported as **unknown**.
The tool always prints the raw support value beside
the label and carries the inference note in its JSON,
in every command's output. When you explain a tally,
keep the label attached to its evidence: say "support
0 (read as YES — see the inference note)", or quote
both the raw value and the label. Never present a
label as something the DAO documented, and never call
an unconfirmed support value a NO vote.

## Verify and the address mapping

Votes are recorded under platform-side sidechain
addresses. No public source maps a member's classic
XRPL address to the sidechain address their votes are
recorded under, and the tool does not convert one into
the other. `verify` therefore has two input forms:

- A **0x sidechain address**, used exactly as supplied.
  The answer reports the votes recorded under that
  address on the contract. **Ownership of the supplied
  address is unverified**: the answer establishes that
  votes exist under the address, not who controls it.
  When no vote matches, the answer is scoped to the
  read: no matching vote found in the completed
  explorer response. Never restate it as proof that
  no vote exists.
  If several votes match, all are reported and the
  result is flagged ambiguous — no DAO rule resolves
  multiple votes, so never pick one and present it as
  the answer.
- An **XRPL classic address** (r...). The result is
  `mapping-unavailable`. This is not a vote answer in
  either direction: it does not mean the member voted,
  and it does not mean they did not. Say exactly that.
  If the user knows their DAO sidechain address, run
  `verify` with the 0x form.

Do not go hunting for a member's sidechain address in
the events, and do not infer it from weights. If the
user cannot supply a sidechain address, say the check
cannot be produced from the classic address today, and
that a mapping source is an open spec item.

## Failure behavior (SPEC.md section 6)

- An event with an invalid shape stops the decode for
  that contract and the command fails, naming the
  source and the contract. There is no partial tally.
  Never quote a number from a failed run.
- A failed or incomplete page chain fails the whole
  read. A partial proposal list never presents as
  complete, and a failed `watch` read leaves the
  previous state file untouched.
- A malformed source record produces the structured
  error object, never a traceback. Report it as a
  source failure.
- The tool makes one attempt per request and does not
  retry in a loop. If a run fails on a source error,
  report the failure; a later manual retry is a new
  run.
- Exit code 1 plus an error object on stderr is the
  failure signal. Exit code 0 plus a JSON object on
  stdout is the only success shape. (`verify` with a
  classic address exits 0 with a `mapping-unavailable`
  result: the command succeeded, the mapping does not
  exist.)

## Distribution

This package ships a fully synthetic test fixture:
a proposal #74-shaped logs response in which every
individual value - weights, timestamps, block
positions, voter topics, and hashes - is generated,
not copied. Only the event count, the support
value, the proposal UUID, and the exact aggregate
are preserved, so no event in the fixture can be
correlated with a real chain event. The raw chain
evidence and the pre-release development history
are retained in a private audit archive held by the
maintainers and are not part of this package. See
DISTRIBUTION.md.

## Tests

Offline, standard library only:

```
python3 -m unittest discover -s tests -v
```

The suite pins the proposal #74 golden aggregate (24
votes, support 0 total 45,993, proposalId
f93dcdf8-07e3-44c5-a0ee-c3032bb35cc3) against the
fully synthetic fixture, the base58 encoding mathematics on
non-identifying vectors, the strict decode and
pagination rules, the proposal admission rules, the
verify identity rules, exact weight formatting, and
the watch state behavior.
