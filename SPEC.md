# XAO Governance Reader — Spec v0.4 (DRAFT)

Status: draft for SOL re-review. Revised 2026-12-17
under SOL's re-review of v0.3: targeted amendments to
sections 5–7 state the three remaining rules (event
identity consistency checked before event
classification, with the block hash in the comparison;
repeated cursors judged on the canonical request
representation; full-string format validation). The
F2 and F5 closures and the F1, F6, and F7 rulings from
the earlier rounds stand unchanged. Owner ruling
set, 2026-12-17: XAO-only scope. Voter attribution
held. Home is the Building it Higher org. Nothing in
this spec authorizes a release.

## 1. Purpose

The skill reads XAO DAO governance state from the XRPL
EVM sidechain. It gives an agent the proposal index, the
VoteCast event totals for a proposal, and a check of the
votes recorded under one supplied sidechain address. It
is a companion to the XRPL Muse skill. It is a
separate skill. It does not extend that skill.

## 2. Boundaries

- Read-only. The skill holds no keys. It signs nothing.
  It sends no transactions. It writes only its own local
  watch state file.
- XAO-only, enforced. A contract is read as a proposal
  only when it belongs to the validated proposal set
  (section 5). A second DAO is a new spec, not a config
  change.
- Attribution hold. The skill never lists who voted. It
  never maps a vote to a member. One exception: the
  `verify` command answers for one sidechain address
  that the user supplies. Ownership of a supplied
  address is reported as unverified. A classic XRPL
  address is not a voting identity: `verify` returns
  `mapping-unavailable` for one, and gives no vote
  answer, until an authoritative mapping source exists.
  Aggregate counts and weights are public output. Voter
  identities are not.
- Public sources only. The skill reads a public
  explorer API and a public chain RPC. It uses no
  account, no login, and no credential.

## 3. The machine (evidence, 2026-12-17)

- Each proposal has one contract on the XRPL EVM
  sidechain. The contract is an EIP-1967 proxy. All
  proposal contracts share one implementation:
  0xc32e0DA2738902c86fc2C3aFE5e090Ac61254974.
- One creator created the proposal contracts:
  0x34D3267D80828BcB4e72d8aCf2ffD3787A3cb085. The
  creator is the index source for the proposal list.
- Members never call these contracts. A member signs a
  request in Xaman on XRPL. The DAO relay delivers the
  vote through a router contract:
  0x964bFe25f81998139EA04489E600B65b8117Dbf0. The
  proposal contract accepts calls from the router only.
- Votes are recorded under platform-side sidechain
  addresses. No public source maps a member's classic
  XRPL address to the address their votes are recorded
  under. The mapping, if one exists, is the DAO's own.
- Each vote emits one event:
  VoteCast(address voter, string proposalId,
  uint8 support, uint256 weight).
  Event topic:
  0xed6cc63d9aaa533569c7bd9ceff93dd3c4ba5d07a68819b83652de1f311f3ca7.
  The voter field is the sidechain address the vote is
  recorded under. The proposalId field is the DAO app
  proposal UUID. The weight field uses 18 decimals. One
  XRP of snapshot balance is one unit of weight before
  scaling.
- Support values: 0 is read as YES. Evidence: on
  proposal #74 the 24 events with support 0 sum to
  45,993, the exact quorum figure in the DAO app. The
  spec records this as a labelled inference, not a
  documented fact. No other support value carries a
  label: the evidence does not establish one, so every
  other value is reported as unknown. Every output
  carries the raw support value beside the label and
  the inference note.
- The implementation source is not verified on the
  explorer. Function names in this spec come from public
  signature databases matched against the deployed
  bytecode. Event decoding does not depend on the source.

## 4. Data sources

- Explorer API: https://explorer.xrplevm.org/api/v2
  (internal transactions, logs). This is the active
  data source in v0.4.
- Chain RPC: https://rpc.xrplevm.org. Used for one
  read: the chain ID check at proposal admission
  (chain ID 1440000). No other RPC read is implemented.
- Documents and IPFS: not implemented in v0.4. The
  proposal UUID is reported as data. No document fetch
  runs.
- The explorer contract count and the DAO app proposal
  count are distinct numbers. The skill reports the
  chain count and says so. Reconciling the two counts
  is an open research item.

## 5. Commands

The CLI is one Python file. It uses the standard library
only. On success it prints one JSON object to stdout and
one plain summary line to stderr. On failure it prints
a structured error object to stderr and exits 1.

Proposal admission comes first. `tally` and `verify`
validate the target before any vote is read: the chain
ID matches the configured chain; the contract comes
from the creator enumeration; the creation record
carries implementation evidence that matches the
configured implementation. Missing evidence means the
contract is not admitted. A contract outside the set
gets a structured refusal, never a tally.

Enumeration validates creation provenance. A creation
record admits a contract only when all of these hold:
the record's creator (its from hash) is the configured
creator — the explorer endpoint returns transactions
associated with an address, not only creations it
performed; the record is a successful create or
create2; the contract and implementation addresses
are well-formed; and the implementation evidence
matches. Records for one contract that disagree on
the creator or on the implementation set are
contradictory evidence and refuse the read.

- `proposals` — list the validated proposal contracts,
  newest first. Each row: contract address, creation
  time, vote count, event total weight, last vote time,
  and the observed block range of the read. A contract
  with no VoteCast events still lists, with zero counts.
- `tally <contract>` — one admitted proposal: vote
  count, weight per support value with labels, first
  and last vote times, the proposal UUID, and the
  observed block range of the read. The totals are event
  totals: sums of the VoteCast events read. They are
  not a proposal status and not a final outcome. The
  skill has no authoritative state query in v0.4.
  The observed block range is the lowest and highest
  block numbers among the returned records. It does
  not establish that the source examined every block
  between them, and the output labels it as observed.
- `verify <address> <contract>` — two input forms.
  A sidechain 0x address: the votes recorded under
  that address on the admitted contract, each with
  its support value, weight, and time. Ownership of
  the address is unverified and the output says so.
  A negative answer is qualified to the read: no
  matching vote found in the completed explorer
  response. It is never an unqualified statement
  that the address did not vote. If more than one
  vote matches, all are reported
  and the result is flagged ambiguous: no DAO rule
  resolves multiple votes. A classic XRPL address:
  the result is `mapping-unavailable`, with no vote
  answer in either direction.
- `watch` — compare the validated contract set with
  the local state file. The output is always the JSON
  object plus the summary line. An unchanged set
  reports a new count of zero and the summary line
  "watch: no new proposal contracts". The state file
  is written only after a fully validated enumeration.
  A failed or incomplete read leaves the previous
  state file untouched.

Weights are exact. All weight arithmetic is integer
arithmetic. Each output weight appears twice: the raw
integer as a decimal string, and the exact 18-decimal
formatted string. No float conversion occurs anywhere
in weight handling.

## 6. Failure rules

- Fail closed. An event with an invalid shape stops
  the decode for that contract and reports the stop.
  The skill never guesses a tally.
- Event decoding is strict. The emitter must be the
  queried contract. The topics must be exactly the
  VoteCast topic and one voter topic, with zero
  address padding. The data must have the exact
  canonical length for its string, with zero string
  padding. The timestamp must be present and
  parseable. The event identity (transaction hash
  and log index) must be present. All votes of one
  contract must carry one proposal UUID.
- One strict hex layer validates raw source text
  before it becomes bytes or a number: 0x-prefixed,
  the exact length for its role, hex digits only.
  A sign, an underscore, or whitespace in the source
  text refuses the record. Format validation is
  full-string: the whole value must match the format,
  so a trailing newline or any other extra character
  refuses the record. The transaction hash must
  be 32 bytes. The log index must be a true integer,
  never a boolean, and not negative. The proposal
  UUID must match the canonical hyphenated format.
  A signature topic that is missing or not valid
  32-byte hex refuses the read; a well-formed topic
  for a different event is skipped.
- Pagination is strict. Every page must carry the
  items list and the next-page cursor field. An
  explicit null cursor is the only terminal shape.
  A missing, false, or empty cursor fails the read.
  Cursor contents are validated against the
  supported cursor schema: an unsupported field or
  a non-scalar value fails the read. A repeated
  cursor fails the read. A repeat is judged on the
  canonical request representation — the exact query
  string the request carries — not on the raw JSON:
  two cursors that build the same request are the
  same cursor. Event identity consistency is
  checked for every record before event
  classification. Two records that share an event
  identity (transaction hash and log index) must
  carry identical evidence: the block hash, when
  supplied, and the canonical payload (the topics
  and the data). A difference fails the read,
  including a difference between a VoteCast record
  and an unrelated record that shares its identity:
  an unrelated event cannot conceal contradictory
  evidence about a VoteCast event. An exact
  duplicate event counts once. A conflicting
  duplicate — the same identity with any differing
  field — fails the read. Each read records the
  observed block range of its returned records.
- A malformed source record produces the documented
  structured error. It never produces a traceback.
  Transport failures, including a response body that
  is not valid UTF-8, reach the same boundary.
- A source error names the source and the contract.
  A partial list never presents as complete.
- The skill respects explorer rate limits. It pages
  results. It does not retry in a loop.

## 7. Tests

- Golden fixture: a fully synthetic proposal
  #74-shaped logs response. Every individual value
  is generated: new individual weights, independent
  timestamps and block positions, synthetic voter
  topics and hashes, and a changed event sequence.
  The fixture preserves only the record count (27
  records, 24 of them VoteCast), the support value,
  the proposal UUID (a public identifier), and the
  exact aggregate. The decode must yield 24 votes,
  support 0 total 45,993, proposalId
  f93dcdf8-07e3-44c5-a0ee-c3032bb35cc3. The golden
  test pins the count, the support value, the UUID,
  and the aggregate — never an individual weight,
  timestamp, or block, so no fixture event can be
  correlated with a real chain event. The raw
  evidence sits in the private audit archive (see
  DISTRIBUTION.md).
- Regression tests cover each correction F1-F7 from
  the v0.1 review, the F2-F5 remainders from the
  v0.2 re-review, and the three targeted corrections
  from the v0.3 re-review (identity consistency
  before classification, request-equivalent cursors,
  full-string format validation).
- Encoding tests pin the base58 conversion
  mathematics on non-identifying vectors.
- Watch: a fixture state file plus one new contract
  yields exactly one new-contract line, and a failed
  read preserves the previous state file.

## 8. Open items (not in v0.4)

- An authoritative mapping source for classic XRPL
  addresses. Until one exists, `verify` answers
  `mapping-unavailable` for them.
- Proposal titles and documents in `proposals`
  output. The chain holds no titles. A title source
  needs the app share page per UUID. Decide later.
- A live result call (final outcome state) per
  proposal. Event totals cover the voting window.
  Final outcome state needs an authoritative query.
- Naming. Working name: xao-governance-reader.
