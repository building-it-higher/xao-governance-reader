#!/usr/bin/env python3
"""XAO Governance Reader - read-only CLI for XAO DAO governance state.

Reads XAO DAO proposal contracts on the XRPL EVM sidechain through the
public Blockscout explorer API. Standard library only. No keys, no
signing, no transactions. The only write is the local watch state file.

Commands (see SPEC.md and SKILL.md):
  proposals                 list proposal contracts from the creator
  tally <contract>          aggregate the VoteCast events of one contract
  verify <address> <contract>
                            answer whether one supplied address voted
  watch                     report proposal contracts new since last run

Output convention: on success, one JSON object goes to stdout and one
plain summary line goes to stderr. On failure, an error JSON object
goes to stderr and the exit code is 1. A failure never prints a
partial result as if it were complete (SPEC.md section 6).

Fix round 2026-12-17 (SOL REVISE verdict, findings F1-F7):
  F1  verify never converts a classic XRPL address into a vote
      answer. A classic address returns mapping-unavailable. A
      supplied sidechain address is answered with its ownership
      marked unverified.
  F2  tally and verify admit only contracts in the validated
      proposal set: chain identity, creator origin, and approved
      implementation are all checked first.
  F3  pagination validates the response schema on every page,
      detects repeated cursors, deduplicates events by identity,
      and records the block range each read covered.
  F4  event decoding is strict: provenance, canonical ABI shape,
      one proposal UUID per contract, timestamps, event identity.
  F6  weights are exact integer strings end to end. No float and
      no Decimal anywhere in weight handling.
  F7  only support 0 carries a label (YES, a labelled inference).
      Every other support value is reported as unknown.

Fix round 2, 2026-12-17 (SOL re-review of v0.2, remainders of
F2-F5; F1, F6, F7 stand closed and unchanged):
  F2  enumeration validates creation provenance: the creator of
      record, a successful create or create2, well-formed
      contract and implementation addresses, and no
      contradictory creation evidence for one contract.
  F3  an exact duplicate event counts once; a conflicting
      duplicate (same identity, any differing field) fails the
      read. Cursor contents are schema-validated. Coverage is
      reported as the observed block range of the returned
      records, never as proven chain coverage, and a negative
      verify result is qualified to the completed explorer
      response.
  F4  one strict hex layer validates every raw source value
      before it becomes bytes or a number: signs, underscores,
      and whitespace refuse. Transaction hash, log index,
      timestamp, and the proposal UUID format are validated.
      Transport and timestamp failures reach the structured
      error boundary, never a traceback.
  F5  the shipped golden fixture is fully synthetic: new
      individual weights, timestamps, and block positions.
      Only the event count, the support value, the proposal
      UUID, and the exact aggregate are preserved.

All chain-specific values (API base, chain ID, creator,
implementation, router, event topic, support labels) live in
config.json beside this file. No address is hardcoded in the
logic below.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "config.json")
MAX_PAGES = 500
HTTP_TIMEOUT = 30

# ---------------------------------------------------------------- errors


class ReaderError(Exception):
    """Base failure. Carries the source and contract for the report."""

    def __init__(self, message, source=None, contract=None, code=None):
        super().__init__(message)
        self.message = message
        self.source = source
        self.contract = contract
        self.code = code

    def to_json(self):
        out = {"error": self.message}
        if self.code:
            out["code"] = self.code
        if self.source:
            out["source"] = self.source
        if self.contract:
            out["contract"] = self.contract
        return out


class SourceError(ReaderError):
    """A data source failed, or a read ended incomplete or invalid."""


class DecodeError(ReaderError):
    """An event had an invalid shape. The decode stops; nothing is guessed."""


# ---------------------------------------------------------------- config


def load_config(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except OSError as exc:
        raise ReaderError(f"cannot read config file {path}: {exc}")
    except json.JSONDecodeError as exc:
        raise ReaderError(f"config file {path} is not valid JSON: {exc}")
    for key in ("explorer_api_base", "creator_address",
                "implementation_address", "votecast_topic", "chain_id"):
        if key not in cfg:
            raise ReaderError(f"config file {path} is missing '{key}'")
    cfg.setdefault("support_labels", {"0": "YES"})
    return cfg


def support_label(cfg, support):
    """The label for a raw support value.

    Only values with evidence in config carry a label. Every other
    value is unknown (F7). The raw value is always reported too.
    """
    return cfg.get("support_labels", {}).get(str(support), "unknown")


# ---------------------------------------------------------------- http


def http_get_json(url, source):
    """One GET, one attempt. The reader never retries in a loop."""
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read().decode("utf-8")
    except UnicodeDecodeError:
        raise SourceError("response was not valid UTF-8",
                          source=source)
    except (urllib.error.URLError, OSError) as exc:
        raise SourceError(f"request failed: {exc}", source=source)
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise SourceError("response was not valid JSON", source=source)


def http_post_json(url, payload, source):
    """One JSON-RPC POST, one attempt. Used for the chain ID check."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            text = resp.read().decode("utf-8")
    except UnicodeDecodeError:
        raise SourceError("response was not valid UTF-8",
                          source=source)
    except (urllib.error.URLError, OSError) as exc:
        raise SourceError(f"request failed: {exc}", source=source)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise SourceError("response was not valid JSON", source=source)


# ------------------------------------------------- strict validation
#
# One strict layer turns raw source text into bytes or numbers
# (F4). Python's int(text, 16) accepts a leading sign and embedded
# underscores, so it is never used as a validator: text must be
# 0x-prefixed, non-empty, even-length, and hex digits only.
# Signs, underscores, whitespace, and empty strings refuse.
# Format checks use fullmatch: a `$` end anchor also matches
# just before a trailing newline, so .match() would admit one.

_HEX_BODY = re.compile(r"[0-9a-fA-F]+")
UUID_FORMAT = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def strict_hex_bytes(text, what, error, expected_bytes=None):
    """Parse canonical 0x hex into bytes, or raise `error`.

    `error` is a ready-to-raise ReaderError instance factory: the
    caller passes a callable taking the message.
    """
    if not isinstance(text, str) or not text.startswith("0x"):
        raise error(f"{what} is missing or not 0x-prefixed hex")
    body = text[2:]
    if not body or len(body) % 2 != 0 or not _HEX_BODY.fullmatch(body):
        raise error(f"{what} is not canonical hex")
    if expected_bytes is not None and len(body) != expected_bytes * 2:
        raise error(f"{what} is {len(body) // 2} bytes, "
                    f"expected {expected_bytes}")
    return bytes.fromhex(body)


def strict_address(text, what, error):
    """Parse a canonical 20-byte address; return it lowercased."""
    raw = strict_hex_bytes(text, what, error, expected_bytes=20)
    return "0x" + raw.hex()


def is_valid_timestamp(value):
    """True for a string that parses as an ISO 8601 timestamp."""
    if not isinstance(value, str) or not value:
        return False
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def check_chain_id(cfg):
    """Confirm the sidechain RPC reports the configured chain ID (F2).

    Chain identity is part of proposal admission: a tally from the
    wrong chain is not XAO governance data.
    """
    rpc = cfg.get("rpc_base")
    if not rpc:
        raise SourceError("config has no rpc_base; chain identity "
                          "cannot be validated", source="chain id check")
    resp = http_post_json(rpc, {"jsonrpc": "2.0", "id": 1,
                                "method": "eth_chainId", "params": []},
                          "chain id check")
    if not isinstance(resp, dict) or not isinstance(resp.get("result"), str):
        raise SourceError("chain id response has an unexpected shape",
                          source="chain id check")
    result = resp["result"]
    if not isinstance(result, str) or not result.startswith("0x") \
            or not _HEX_BODY.fullmatch(result[2:] or ""):
        raise SourceError("chain id response is not a hex quantity",
                          source="chain id check")
    seen = int(result[2:], 16)
    if seen != cfg["chain_id"]:
        raise SourceError(
            f"chain id mismatch: RPC reports {seen}, config expects "
            f"{cfg['chain_id']}", source="chain id check")
    return seen


# ---------------------------------------------------------------- paging


def _cursor_key(params):
    """The canonical request representation of a cursor (F3).

    The exact query string the HTTP layer sends for these
    params: keys in sorted order, values encoded by
    urlencode. Repeat detection compares this form, so two
    JSON cursors that build the same request - the integer
    100 and the string "100" - are the same cursor. The
    request URL in fetch_all_pages is built with this same
    function, so the comparison cannot drift from the
    request it stands for.
    """
    return urllib.parse.urlencode(sorted(params.items()))


# The cursor fields the explorer's list endpoints actually return
# (observed on the logs and internal-transactions endpoints). A
# cursor carrying any other field, or a value that is not a plain
# scalar, is not a cursor this reader can trust (F3).
CURSOR_KEYS = frozenset(
    {"block_number", "index", "items_count", "transaction_index"})

COVERAGE_NOTE = (
    "The block range is the observed range: the lowest and "
    "highest block numbers among the records the source "
    "returned. It does not establish that the source examined "
    "every block between them.")


def _validate_cursor(nxt, source, contract):
    """Validate the contents of a non-terminal cursor (F3)."""
    for key, value in nxt.items():
        if key not in CURSOR_KEYS:
            raise SourceError(
                f"pagination cursor carries an unsupported field "
                f"{key!r}; the read cannot be proven complete",
                source=source, contract=contract)
        if isinstance(value, bool) or \
                not isinstance(value, (int, str)) or \
                (isinstance(value, str) and not value):
            raise SourceError(
                f"pagination cursor field {key!r} has an invalid "
                f"value; the read cannot be proven complete",
                source=source, contract=contract)


def fetch_all_pages(cfg, path, source, contract=None):
    """Fetch every page of a Blockscout list endpoint (F3).

    Returns (items, coverage). The response schema is validated on
    every page: the items field must be a list of objects, and
    next_page_params must be present. An explicit null is the only
    terminal cursor. A non-empty object is a cursor to follow; its
    contents are validated against the supported cursor schema,
    and a repeated cursor - judged on the canonical request
    representation, not the raw JSON - fails the read. Missing, false,
    empty-object, or any other shape is a schema error and the
    whole read fails: a partial list never presents as complete.

    Coverage records the page count, the item count, and the
    observed block range of the returned records. The range is
    what the source returned; it is not proof that the source
    examined every block inside it (F3).
    """
    base = cfg["explorer_api_base"].rstrip("/")
    items = []
    blocks = []
    params = None
    seen_cursors = set()
    pages = 0
    for _ in range(MAX_PAGES):
        url = base + path
        if params:
            url += "?" + _cursor_key(params)
        page = http_get_json(url, source)
        pages += 1
        if not isinstance(page, dict) or \
                not isinstance(page.get("items"), list):
            raise SourceError("unexpected response shape (no items list)",
                              source=source, contract=contract)
        for entry in page["items"]:
            if not isinstance(entry, dict):
                raise SourceError(
                    "unexpected response shape (a list entry is not "
                    "an object)", source=source, contract=contract)
            block = entry.get("block_number")
            if isinstance(block, int) and not isinstance(block, bool):
                blocks.append(block)
            items.append(entry)
        if "next_page_params" not in page:
            raise SourceError(
                "response is missing next_page_params; the read "
                "cannot be proven complete",
                source=source, contract=contract)
        nxt = page["next_page_params"]
        if nxt is None:
            coverage = {
                "pages": pages,
                "items": len(items),
                "observed_block_min": min(blocks) if blocks else None,
                "observed_block_max": max(blocks) if blocks else None,
                "coverage_note": COVERAGE_NOTE,
            }
            return items, coverage
        if not isinstance(nxt, dict) or not nxt:
            raise SourceError(
                "next_page_params has an invalid shape; the read "
                "cannot be proven complete",
                source=source, contract=contract)
        _validate_cursor(nxt, source, contract)
        key = _cursor_key(nxt)
        if key in seen_cursors:
            raise SourceError(
                "the source repeated a pagination cursor; the read "
                "is not trustworthy", source=source, contract=contract)
        seen_cursors.add(key)
        params = nxt
    raise SourceError(f"page chain exceeded {MAX_PAGES} pages; "
                      "treating the list as incomplete",
                      source=source, contract=contract)


def fetch_logs(cfg, contract):
    source = f"explorer logs for {contract}"
    return fetch_all_pages(cfg, f"/addresses/{contract}/logs",
                           source, contract=contract)


# ---------------------------------------------------------------- events

VOTECAST_SIGNATURE = "VoteCast(address,string,uint8,uint256)"


def is_votecast(item, cfg):
    """True when the item's first topic is the VoteCast topic.

    A pure classifier for well-formed items. decode_logs performs
    the strict shape validation; this helper never raises.
    """
    if not isinstance(item, dict):
        return False
    topics = item.get("topics")
    if not isinstance(topics, list) or not topics:
        return False
    return isinstance(topics[0], str) and \
        topics[0].lower() == cfg["votecast_topic"].lower()


def format_weight(weight_raw):
    """Format a raw 18-decimal weight as an exact decimal string (F6).

    Integer divmod only. Trailing zeros in the fraction are dropped;
    no digit is ever rounded.
    """
    whole, frac = divmod(int(weight_raw), 10 ** 18)
    if frac == 0:
        return str(whole)
    return f"{whole}.{frac:018d}".rstrip("0")


def format_weight_display(weight_raw):
    """format_weight with thousands separators, for summary lines."""
    text = format_weight(weight_raw)
    if "." in text:
        whole, frac = text.split(".", 1)
        return f"{int(whole):,}.{frac}"
    return f"{int(text):,}"


def _log_where(item):
    return f"tx {item.get('transaction_hash')} index {item.get('index')}"


def _effective_topics(item, contract):
    """Validate and normalize the topics field of a log item (F4).

    The explorer pads the topics array with trailing null entries.
    Trailing nulls are presentation padding and are dropped. Any
    other null, a missing field, or a non-list value is malformed.
    Returns the list of real topics.
    """
    topics = item.get("topics")
    if not isinstance(topics, list):
        raise DecodeError("log item has no topics list; the event "
                          "cannot be classified",
                          contract=contract)
    trimmed = list(topics)
    while trimmed and trimmed[-1] is None:
        trimmed.pop()
    if any(t is None for t in trimmed):
        raise DecodeError("log item has a null topic in a "
                          "non-trailing position", contract=contract)
    if not trimmed:
        raise DecodeError("log item has no topics; the event "
                          "cannot be classified", contract=contract)
    if not all(isinstance(t, str) for t in trimmed):
        raise DecodeError("log item has a non-string topic",
                          contract=contract)
    return trimmed


def decode_votecast(item, cfg, contract):
    """Decode one VoteCast log item under strict ABI rules (F4).

    Any deviation from the canonical shape raises DecodeError:
    provenance (the emitter is the queried contract), exactly the
    signature topic and one voter topic, zero address padding, the
    exact canonical data length with zero string padding, a valid
    timestamp, and a complete event identity. Every raw value
    passes the strict hex layer before it becomes bytes or a
    number: a sign, an underscore, or whitespace in the source
    text refuses the record.
    """
    where = _log_where(item)

    def err(message):
        return DecodeError(message, contract=contract)

    topics = _effective_topics(item, contract)
    strict_hex_bytes(topics[0], "VoteCast signature topic", err,
                     expected_bytes=32)
    if topics[0].lower() != cfg["votecast_topic"].lower():
        raise DecodeError(f"event topic is not VoteCast ({where})",
                          contract=contract)
    if len(topics) != 2:
        raise DecodeError(
            f"VoteCast event has {len(topics)} topics, expected "
            f"exactly 2 ({where})", contract=contract)
    voter_raw = strict_hex_bytes(topics[1], "VoteCast voter topic",
                                 err, expected_bytes=32)
    if voter_raw[:12] != b"\x00" * 12:
        raise DecodeError(
            f"VoteCast voter topic has nonzero address padding "
            f"({where})", contract=contract)
    voter = "0x" + voter_raw[12:].hex()

    emitter_field = item.get("address")
    if isinstance(emitter_field, dict):
        emitter_field = emitter_field.get("hash")
    emitter = strict_address(emitter_field,
                             "VoteCast emitter address", err)
    if emitter != contract.lower():
        raise DecodeError(
            f"VoteCast event was emitted by {emitter}, not the "
            f"queried contract ({where})", contract=contract)

    tx_raw = strict_hex_bytes(item.get("transaction_hash"),
                              "VoteCast transaction hash", err,
                              expected_bytes=32)
    tx_hash = "0x" + tx_raw.hex()
    log_index = item.get("index")
    if isinstance(log_index, bool) or not isinstance(log_index, int) \
            or log_index < 0:
        raise DecodeError(f"VoteCast event has no valid log index "
                          f"({where})", contract=contract)
    timestamp = item.get("block_timestamp")
    if not is_valid_timestamp(timestamp):
        raise DecodeError(f"VoteCast event has no valid block "
                          f"timestamp ({where})", contract=contract)

    raw = strict_hex_bytes(item.get("data"), "VoteCast data", err)
    if len(raw) < 4 * 32 or len(raw) % 32 != 0:
        raise DecodeError(f"VoteCast data has an unexpected length "
                          f"({where})", contract=contract)
    words = [int.from_bytes(raw[i:i + 32], "big")
             for i in range(0, len(raw), 32)]
    if words[0] != 0x60:
        raise DecodeError(f"VoteCast string offset is {words[0]:#x}, "
                          f"expected 0x60 ({where})", contract=contract)
    support = words[1]
    if support > 255:
        raise DecodeError(f"VoteCast support {support} does not fit "
                          f"uint8 ({where})", contract=contract)
    weight_raw = words[2]
    strlen = words[3]
    expected_len = 4 * 32 + (strlen + 31) // 32 * 32
    if len(raw) != expected_len:
        raise DecodeError(
            f"VoteCast data length does not match its string "
            f"length; trailing or missing bytes ({where})",
            contract=contract)
    string_bytes = raw[4 * 32:4 * 32 + strlen]
    padding = raw[4 * 32 + strlen:]
    if any(padding):
        raise DecodeError(f"VoteCast string padding is not zero "
                          f"({where})", contract=contract)
    try:
        proposal_id = string_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise DecodeError(f"VoteCast proposalId is not valid UTF-8 "
                          f"({where})", contract=contract)
    if not UUID_FORMAT.fullmatch(proposal_id):
        raise DecodeError(
            f"VoteCast proposalId {proposal_id!r} is not a "
            f"canonical UUID ({where})", contract=contract)
    return {
        "voter": voter,
        "support": support,
        "support_label": support_label(cfg, support),
        "weight": format_weight(weight_raw),
        "weight_raw": str(weight_raw),
        "proposal_id": proposal_id,
        "timestamp": timestamp,
        "tx_hash": tx_hash,
        "block_number": item.get("block_number"),
        "log_index": log_index,
    }


def _record_identity(item, contract):
    """Validate and return a log record's event identity (F3).

    The identity is the transaction hash and the log index.
    Both must be present and canonical before the record is
    classified: identity consistency is checked for every
    record, VoteCast or not, so an unrelated event cannot
    conceal contradictory evidence about a VoteCast event.
    """
    def err(message):
        return DecodeError(message, contract=contract)

    tx_raw = strict_hex_bytes(item.get("transaction_hash"),
                              "event transaction hash", err,
                              expected_bytes=32)
    log_index = item.get("index")
    if isinstance(log_index, bool) or not isinstance(log_index, int) \
            or log_index < 0:
        raise DecodeError("log record has no valid log index; "
                          "its event identity cannot be "
                          "established", contract=contract)
    return ("0x" + tx_raw.hex(), log_index)


def _record_fingerprint(item, topics):
    """Canonical fingerprint of a raw log record (F3).

    Covers the block hash when the record supplies one and
    the canonical event payload: the effective topics and
    the data, with hex case normalized. Two records that
    share an identity must share this fingerprint exactly;
    any difference is contradictory evidence.
    """
    block_hash = item.get("block_hash")
    if isinstance(block_hash, str):
        block_hash = block_hash.lower()
    data = item.get("data")
    payload = {
        "block_hash": block_hash,
        "topics": [t.lower() for t in topics],
        "data": data.lower() if isinstance(data, str) else data,
    }
    return json.dumps(payload, sort_keys=True, default=repr)


def decode_logs(items, cfg, contract):
    """Decode every VoteCast in a log list under the strict rules.

    A well-formed event with a different signature topic is not a
    VoteCast and is skipped. A malformed signature topic refuses
    the read: it cannot be classified (F4). Identity consistency
    is checked for every record before that classification: two
    records that share an event identity (transaction hash and
    log index) must carry identical evidence - the block hash
    when supplied, and the canonical payload - or the read
    fails. An unrelated event therefore cannot conceal a
    conflicting VoteCast, and an exact duplicate record is
    consistent by construction (F3). An exact duplicate vote
    counts once. A conflicting duplicate, the same identity
    with any differing field, fails the read: the tally must
    never depend on page order (F3). All votes of one contract
    must carry one proposal UUID; a conflict fails the decode
    for the contract (F4).
    """
    votes = []
    seen = {}
    seen_records = {}
    for item in items:
        if not isinstance(item, dict):
            raise DecodeError("a log entry is not an object; the "
                              "record is malformed", contract=contract)
        topics = _effective_topics(item, contract)
        strict_hex_bytes(
            topics[0], "event signature topic",
            lambda m: DecodeError(m, contract=contract),
            expected_bytes=32)
        identity = _record_identity(item, contract)
        record_fingerprint = _record_fingerprint(item, topics)
        if identity in seen_records:
            if seen_records[identity] != record_fingerprint:
                raise DecodeError(
                    f"conflicting records share one event "
                    f"identity (tx {identity[0]} index "
                    f"{identity[1]}) with different payloads; "
                    f"the read is not trustworthy",
                    contract=contract)
        else:
            seen_records[identity] = record_fingerprint
        if topics[0].lower() != cfg["votecast_topic"].lower():
            continue
        vote = decode_votecast(item, cfg, contract)
        fingerprint = (vote["voter"], vote["support"],
                       vote["weight_raw"], vote["proposal_id"],
                       vote["timestamp"], vote["block_number"])
        if identity in seen:
            if seen[identity] != fingerprint:
                raise DecodeError(
                    f"conflicting duplicate events share one "
                    f"identity (tx {vote['tx_hash']} index "
                    f"{vote['log_index']}) with different "
                    f"payloads; the read is not trustworthy",
                    contract=contract)
            continue
        seen[identity] = fingerprint
        votes.append(vote)
    proposal_ids = {v["proposal_id"] for v in votes}
    if len(proposal_ids) > 1:
        raise DecodeError(
            f"one contract carries more than one proposalId: "
            f"{sorted(proposal_ids)}", contract=contract)
    return votes


def aggregate_votes(contract, votes, cfg):
    """Build the tally object for one contract from decoded votes.

    Totals are event totals: the sum of the VoteCast events read.
    They are not a proposal status and not a final outcome (F7).
    Weights stay exact integer strings (F6).
    """
    proposal_ids = sorted({v["proposal_id"] for v in votes})
    if len(proposal_ids) > 1:
        raise DecodeError("one contract carries more than one "
                          f"proposalId: {proposal_ids}", contract=contract)
    by_support = {}
    total_raw = 0
    for vote in votes:
        raw = int(vote["weight_raw"])
        total_raw += raw
        entry = by_support.setdefault(
            vote["support"],
            {"support": vote["support"],
             "support_label": vote["support_label"],
             "vote_count": 0, "_raw": 0})
        entry["vote_count"] += 1
        entry["_raw"] += raw
    support_rows = []
    for support in sorted(by_support):
        entry = by_support[support]
        support_rows.append({
            "support": entry["support"],
            "support_label": entry["support_label"],
            "vote_count": entry["vote_count"],
            "total_weight": format_weight(entry["_raw"]),
            "total_weight_raw": str(entry["_raw"]),
        })
    timestamps = [v["timestamp"] for v in votes if v["timestamp"]]
    return {
        "contract": contract,
        "proposal_id": proposal_ids[0] if proposal_ids else None,
        "vote_count": len(votes),
        "total_weight": format_weight(total_raw),
        "total_weight_raw": str(total_raw),
        "by_support": support_rows,
        "first_vote_at": min(timestamps) if timestamps else None,
        "last_vote_at": max(timestamps) if timestamps else None,
        "support_labels_note": cfg.get("support_labels_note"),
    }


# ------------------------------------------------- xrpl encoding math
#
# The functions below are pure base58 encoding mathematics. They are
# retained as a utility and pinned by encoding tests. NO command path
# uses them to answer a vote question: a classic address is not a DAO
# voting identity, and verify returns mapping-unavailable for one
# (F1, SOL ruling on the verify redesign).

XRPL_ALPHABET = "rpshnaf39wBUDNEGHJKLM4PQRST7VWXYZ2bcdeCg65jkm8oFqi1tuvAxyz"
_XRPL_INDEX = {ch: i for i, ch in enumerate(XRPL_ALPHABET)}


def _b58decode(text):
    num = 0
    for ch in text:
        if ch not in _XRPL_INDEX:
            raise ValueError(f"character {ch!r} is not in the XRPL "
                             "base58 alphabet")
        num = num * 58 + _XRPL_INDEX[ch]
    pad = len(text) - len(text.lstrip(XRPL_ALPHABET[0]))
    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    return b"\x00" * pad + body


def _b58encode(raw):
    num = int.from_bytes(raw, "big")
    chars = ""
    while num:
        num, rem = divmod(num, 58)
        chars = XRPL_ALPHABET[rem] + chars
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return XRPL_ALPHABET[0] * pad + chars


def _checksum(payload):
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]


def xrpl_address_to_account_id(address):
    """Convert a classic XRPL address to its 20-byte account ID (hex).

    Encoding mathematics only: verifies the version byte (0x00) and
    the 4-byte double-SHA256 checksum. An account ID is a reversible
    representation of the classic address. It is NOT evidence of a
    DAO voting identity (F1).
    """
    if not isinstance(address, str) or not address.startswith("r"):
        raise ValueError("not an XRPL classic address (must start with 'r')")
    raw = _b58decode(address)
    if len(raw) != 25:
        raise ValueError(f"decoded length is {len(raw)} bytes, expected 25")
    if raw[0] != 0x00:
        raise ValueError(f"version byte is {raw[0]:#x}, expected 0x00")
    if _checksum(raw[:21]) != raw[21:]:
        raise ValueError("checksum mismatch: the address is not valid")
    return "0x" + raw[1:21].hex()


def account_id_to_xrpl_address(account_id_hex):
    """Inverse of xrpl_address_to_account_id. Used by the tests."""
    hexpart = account_id_hex[2:] if account_id_hex.startswith("0x") \
        else account_id_hex
    payload = bytes.fromhex(hexpart)
    if len(payload) != 20:
        raise ValueError("account ID must be 20 bytes")
    body = b"\x00" + payload
    return _b58encode(body + _checksum(body))


def is_classic_address(text):
    """True when the text is a well-formed classic XRPL address."""
    if not isinstance(text, str) or not text.startswith("r"):
        return False
    try:
        xrpl_address_to_account_id(text)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------- commands


def enumerate_proposals(cfg):
    """List the validated proposal contracts, newest first (F2).

    Enumeration source: the creator's internal transactions on the
    explorer API. A creation counts only when its implementation
    evidence is present AND matches the configured implementation.
    Missing evidence means the contract is not admitted. Malformed
    records fail the read with the structured error.
    """
    rows, _coverage = fetch_proposal_index(cfg)
    return rows


def fetch_proposal_index(cfg):
    """The validated proposal set plus the read's coverage (F2, F3).

    A creation counts toward admission only when its evidence is
    complete and consistent (F2):

    - the record's creator (its from hash) is the configured
      creator - the explorer endpoint returns transactions
      associated with an address, not only creations it
      performed, so provenance is checked, never assumed;
    - the record is a successful create or create2;
    - the contract and implementation addresses are
      well-formed, validated through the strict hex layer;
    - the implementation evidence matches the configured
      implementation. Missing evidence means the contract is
      not admitted.

    Records for one contract that disagree on the creator or on
    the implementation set are contradictory evidence and
    refuse the read. Malformed records refuse the read with the
    structured error.
    """
    check_chain_id(cfg)
    creator = cfg["creator_address"].lower()
    impl = cfg["implementation_address"].lower()
    source = f"explorer internal transactions for creator {creator}"
    items, coverage = fetch_all_pages(
        cfg, f"/addresses/{cfg['creator_address']}/internal-transactions",
        source, contract=cfg["creator_address"])

    def err(message):
        return SourceError(message, source=source,
                           contract=cfg["creator_address"])

    evidence = {}
    for item in items:
        created = item.get("created_contract")
        if created is None:
            continue
        if not isinstance(created, dict):
            raise SourceError(
                "a creation record is malformed (created_contract "
                "is not an object)", source=source,
                contract=cfg["creator_address"])
        address = strict_address(created.get("hash"),
                                 "creation record contract hash", err)
        sender_field = item.get("from")
        if isinstance(sender_field, dict):
            sender_field = sender_field.get("hash")
        sender = strict_address(sender_field,
                                "creation record creator hash", err)
        impls = created.get("implementations")
        if impls is None:
            impl_hashes = frozenset()
        elif not isinstance(impls, list):
            raise SourceError(
                "a creation record is malformed (implementations "
                "is not a list)", source=source,
                contract=cfg["creator_address"])
        else:
            hashes = []
            for entry in impls:
                if not isinstance(entry, dict):
                    raise SourceError(
                        "a creation record is malformed "
                        "(implementation entry)", source=source,
                        contract=cfg["creator_address"])
                hashes.append(strict_address(
                    entry.get("address_hash"),
                    "creation record implementation hash", err))
            impl_hashes = frozenset(hashes)
        created_at = item.get("timestamp")
        if created_at is not None and \
                not is_valid_timestamp(created_at):
            raise SourceError(
                "a creation record is malformed (timestamp)",
                source=source, contract=cfg["creator_address"])
        record = evidence.setdefault(
            address, {"creators": set(), "impl_sets": set(),
                      "created_at": None, "admitted": False,
                      "display": created.get("hash")})
        record["creators"].add(sender)
        record["impl_sets"].add(impl_hashes)
        successful = item.get("type") in ("create", "create2") \
            and item.get("success") is True
        if successful and sender == creator and impl in impl_hashes:
            record["admitted"] = True
            if record["created_at"] is None or \
                    (created_at or "") < (record["created_at"] or ""):
                record["created_at"] = created_at
    rows = []
    for address, record in evidence.items():
        if len(record["creators"]) > 1 or len(record["impl_sets"]) > 1:
            raise SourceError(
                f"contradictory creation evidence for {address}: "
                f"the records disagree on the creator or the "
                f"implementation", source=source,
                contract=cfg["creator_address"])
        if record["admitted"]:
            rows.append({"contract": record["display"],
                         "created_at": record["created_at"]})
    rows.sort(key=lambda row: row["created_at"] or "", reverse=True)
    return rows, coverage


def require_proposal_contract(cfg, contract):
    """Admit one contract to a tally or verify read, or refuse (F2).

    The contract must be a well-formed address and a member of the
    validated proposal set. Anything else is a structured refusal,
    never a tally.
    """
    if not isinstance(contract, str):
        raise ReaderError(f"{contract!r} is not a contract address",
                          contract=contract, code="invalid-contract")
    strict_address(
        contract, "contract address",
        lambda m: ReaderError(m, contract=contract,
                              code="invalid-contract"))
    rows, _coverage = fetch_proposal_index(cfg)
    admitted = {row["contract"].lower() for row in rows}
    if contract.lower() not in admitted:
        raise ReaderError(
            "the contract is not in the validated XAO proposal set; "
            "refusing to read it as a proposal",
            contract=contract, code="not-a-xao-proposal")
    return contract


def cmd_proposals(cfg, _args):
    rows = []
    entries, index_coverage = fetch_proposal_index(cfg)
    for entry in entries:
        contract = entry["contract"]
        items, coverage = fetch_logs(cfg, contract)
        votes = decode_logs(items, cfg, contract)
        tally = aggregate_votes(contract, votes, cfg)
        rows.append({
            "contract": contract,
            "created_at": entry["created_at"],
            "proposal_id": tally["proposal_id"],
            "vote_count": tally["vote_count"],
            "total_weight": tally["total_weight"],
            "total_weight_raw": tally["total_weight_raw"],
            "last_vote_at": tally["last_vote_at"],
            "source_coverage": coverage,
        })
    out = {
        "creator": cfg["creator_address"],
        "implementation": cfg["implementation_address"],
        "count": len(rows),
        "count_note": "This is the count of proposal contracts on "
                      "the chain index. The DAO app may list a "
                      "different number of proposals; the two "
                      "counts are distinct (SPEC.md section 4).",
        "index_coverage": index_coverage,
        "proposals": rows,
    }
    summary = f"proposals: {len(rows)} proposal contracts from the creator"
    return out, summary


def cmd_tally(cfg, args):
    contract = require_proposal_contract(cfg, args.contract)
    items, coverage = fetch_logs(cfg, contract)
    votes = decode_logs(items, cfg, contract)
    out = aggregate_votes(contract, votes, cfg)
    out["source_coverage"] = coverage
    parts = ", ".join(
        f"support {row['support']} ({row['support_label']}) "
        f"{format_weight_display(int(row['total_weight_raw']))} "
        f"in {row['vote_count']} votes"
        for row in out["by_support"]) or "no votes"
    summary = (f"tally {contract}: {out['vote_count']} VoteCast "
               f"events, {parts}")
    return out, summary


OWNERSHIP_NOTE = (
    "Ownership of the supplied sidechain address is unverified. "
    "This answer reports the votes recorded under that address "
    "only; it does not establish who controls the address.")

MAPPING_NOTE = (
    "No authoritative XRPL-to-sidechain mapping source exists. "
    "Votes are recorded under platform-side sidechain addresses, "
    "and a classic XRPL address cannot be converted into a vote "
    "answer. Supply the sidechain address to check its recorded "
    "votes.")

NEGATIVE_NOTE = (
    "No matching vote found in the completed explorer response. "
    "The answer covers the VoteCast events the explorer "
    "returned for this contract in a completed, schema-validated "
    "read. It is not an authoritative statement that no vote "
    "exists outside that response.")


def cmd_verify(cfg, args):
    supplied = args.address
    if isinstance(supplied, str) and supplied.startswith("0x"):
        target = strict_address(
            supplied, "sidechain address",
            lambda m: ReaderError(m))
        contract = require_proposal_contract(cfg, args.contract)
        items, coverage = fetch_logs(cfg, contract)
        votes = decode_logs(items, cfg, contract)
        matches = [v for v in votes if v["voter"] == target]
        matches.sort(key=lambda v: (v["timestamp"] or "",
                                    v["log_index"]))
        out = {
            "status": "ok",
            "contract": contract,
            "address_supplied": supplied,
            "sidechain_address_checked": target,
            "address_ownership": "unverified",
            "ownership_note": OWNERSHIP_NOTE,
            "voted": bool(matches),
            "matches": len(matches),
            "ambiguous": len(matches) > 1,
            "result_scope": "completed-explorer-response",
            "negative_result_note": None if matches else NEGATIVE_NOTE,
            "votes": [{
                "support": v["support"],
                "support_label": v["support_label"],
                "weight": v["weight"],
                "weight_raw": v["weight_raw"],
                "timestamp": v["timestamp"],
                "tx_hash": v["tx_hash"],
            } for v in matches],
            "support_labels_note": cfg.get("support_labels_note"),
            "source_coverage": coverage,
        }
        if len(matches) > 1:
            summary = (f"verify: {len(matches)} votes are recorded "
                       f"under {target} on {contract}; no DAO rule "
                       f"resolves multiple votes, so all are "
                       f"reported (ambiguous)")
        elif matches:
            vote = matches[0]
            summary = (f"verify: a vote is recorded under {target} "
                       f"on {contract} - support {vote['support']} "
                       f"({vote['support_label']}), weight "
                       f"{vote['weight']}, at {vote['timestamp']} "
                       f"(address ownership unverified)")
        else:
            summary = (f"verify: no matching vote found in the "
                       f"completed explorer response for {target} "
                       f"on {contract}")
        return out, summary
    if is_classic_address(supplied):
        out = {
            "status": "mapping-unavailable",
            "contract": args.contract,
            "address_supplied": supplied,
            "reason": MAPPING_NOTE,
            "support_labels_note": cfg.get("support_labels_note"),
        }
        summary = ("verify: mapping-unavailable - a classic XRPL "
                   "address cannot be converted into a vote answer; "
                   "supply the sidechain address")
        return out, summary
    raise ReaderError(
        "the supplied address is neither a sidechain 0x address "
        "nor a well-formed classic XRPL address")


def load_watch_state(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ReaderError(f"cannot read watch state file {path}: {exc}")
    if not isinstance(state, dict):
        raise ReaderError(f"watch state file {path} has an unexpected shape")
    contracts = state.get("contracts")
    if not isinstance(contracts, dict):
        raise ReaderError(f"watch state file {path} has an unexpected shape")
    return contracts


def validate_state_path(path):
    """Refuse a watch state path that cannot be written safely.

    The operator chooses the path (--state / XAO_READER_STATE),
    but the write itself is defended: the parent must be an
    existing directory, and the target must not be a directory
    or a symlink (a symlinked state file could redirect the
    write somewhere the operator never named).
    """
    parent = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(parent):
        raise ReaderError(
            f"watch state directory {parent} does not exist")
    if os.path.isdir(path):
        raise ReaderError(f"watch state path {path} is a directory")
    if os.path.islink(path):
        raise ReaderError(
            f"watch state path {path} is a symlink; refusing to "
            "write through it")


def save_watch_state(path, contracts):
    validate_state_path(path)
    state = {
        "contracts": contracts,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    parent = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(
        dir=parent, prefix=".watch-state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def diff_new_contracts(known, current):
    """Contracts in current whose address is not in known, newest first."""
    known_keys = {addr.lower() for addr in known}
    new = [row for row in current
           if row["contract"].lower() not in known_keys]
    return sorted(new, key=lambda row: row["created_at"] or "",
                  reverse=True)


def cmd_watch(cfg, args):
    state_path = args.state or os.environ.get(
        "XAO_READER_STATE", os.path.join(SCRIPT_DIR, "watch-state.json"))
    known = load_watch_state(state_path)
    # The enumeration is fully validated before any state write: on
    # an incomplete or failed read the previous state file stays
    # untouched (F3).
    current, coverage = fetch_proposal_index(cfg)
    new = diff_new_contracts(known, current)
    merged = dict(known)
    for row in current:
        merged[row["contract"]] = row["created_at"]
    save_watch_state(state_path, merged)
    out = {
        "new_contracts": new,
        "new_count": len(new),
        "total_contracts": len(current),
        "state_file": state_path,
        "source_coverage": coverage,
    }
    if new:
        summary = "watch: " + "; ".join(
            f"new proposal contract {row['contract']} "
            f"(created {row['created_at']})" for row in new)
    else:
        summary = "watch: no new proposal contracts"
    return out, summary


# ---------------------------------------------------------------- main


def build_parser():
    parser = argparse.ArgumentParser(
        prog="xao_reader.py",
        description="Read-only XAO DAO governance reader "
                    "(XRPL EVM sidechain).")
    parser.add_argument("--config", default=DEFAULT_CONFIG,
                        help="path to config.json "
                             f"(default: {DEFAULT_CONFIG})")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("proposals", help="list proposal contracts")

    p_tally = sub.add_parser("tally", help="tally one proposal contract")
    p_tally.add_argument("contract")

    p_verify = sub.add_parser(
        "verify", help="answer whether one supplied address voted")
    p_verify.add_argument("address",
                          help="a 0x sidechain address; a classic "
                               "XRPL address returns mapping-unavailable")
    p_verify.add_argument("contract")

    p_watch = sub.add_parser("watch", help="report new proposal contracts")
    p_watch.add_argument("--state", default=None,
                         help="watch state file path (default: "
                              "$XAO_READER_STATE or watch-state.json "
                              "beside this script)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.command == "proposals":
            out, summary = cmd_proposals(cfg, args)
        elif args.command == "tally":
            out, summary = cmd_tally(cfg, args)
        elif args.command == "verify":
            out, summary = cmd_verify(cfg, args)
        elif args.command == "watch":
            out, summary = cmd_watch(cfg, args)
        else:  # argparse enforces the set; this is unreachable
            raise ReaderError(f"unknown command {args.command}")
    except ReaderError as exc:
        print(json.dumps(exc.to_json(), indent=2), file=sys.stderr)
        return 1
    except Exception as exc:  # backstop: never a traceback (F4)
        err = ReaderError(f"unexpected internal error: {exc}",
                          code="internal-error")
        print(json.dumps(err.to_json(), indent=2), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    print(summary, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
