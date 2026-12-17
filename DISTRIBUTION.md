# Distribution note — XAO Governance Reader

The release line of this package starts with fresh
history. It contains no commit from the pre-release
development line.

Why: the attribution hold (SPEC.md section 2) extends
to the release package itself. The v0.1 development
artifacts included a raw chain-evidence fixture with
real voter topics and transaction references, a test
vector tied to a real account, and narrative that
permitted correlating an account with particular
votes. SOL's review of v0.1 (finding F5) required that
this material not ship. SOL's re-review of v0.2 added
that a fixture which keeps the original individual
weights and relative timing still fingerprints every
real event, even with its identifiers replaced.

What ships instead:

- A fully synthetic golden fixture. Every individual
  value in it is generated: the weights, the
  timestamps, the block positions, the voter topics,
  and the hashes share nothing with the original
  records, and the event sequence differs. Only the
  event count, the support value, the proposal UUID
  (a public identifier), and the exact golden
  aggregate are preserved, so the golden test pins
  the aggregate and no event in the fixture can be
  correlated with a real chain event.
- Encoding tests on non-identifying vectors only.
- A playbook that states the verify position plainly:
  votes are recorded under platform-side addresses, no
  mapping source exists, and a supplied address's
  ownership is unverified.

What is retained privately:

- The original raw evidence and the full pre-release
  development history are kept in a private audit
  archive held by the maintainers. The archive is not
  part of this package, is not distributed with it,
  and its contents are not reproduced here.

A reader of this package can verify every claim in it
against the public chain and the public explorer API.
Nothing in the package identifies a voter.
