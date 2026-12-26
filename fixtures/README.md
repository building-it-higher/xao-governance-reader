# Fixtures

`proposal-74-logs.json` is a fully synthetic test fixture.
Every individual value in it is generated (see
DISTRIBUTION.md): it contains no real voter data, no keys,
and no executable content.

It is read only by the offline test suite
(`tests/test_xao_reader.py`). The tool itself never loads
it at runtime.

Scanners may pattern-match its explorer-payload shape (a
`metadata` field and repeated parameter fields). That
match is this file's shape, not behavior: the fixture is
inert data, shipped so the golden aggregate test can run
offline.
