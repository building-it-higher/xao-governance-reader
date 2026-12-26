"""Offline tests for xao_reader.py. Standard library only.

Run from the skill directory:
    python3 -m unittest discover -s tests -v

No network access is used. HTTP is faked at the module seam.
The golden fixture is the FULLY SYNTHETIC logs response for
proposal #74's contract: synthetic voter topics, transaction
hashes, timestamps, block positions, and individual weights;
only the event count, the support value, the proposal UUID,
and the exact aggregate are preserved (see DISTRIBUTION.md).
The regression tests pin the corrections from SOL's REVISE
verdict on v0.1 (findings F1-F7, 2026-12-17) and from SOL's
re-review of v0.2 (the F2-F5 remainders, 2026-12-17); the
round-2 tests fail against the v0.2 candidate at 9d7fb12.
The round-3 tests pin the three targeted corrections from
SOL's re-review of v0.3 (F3-A, F3-B, and the F4 end-of-string
remainder) and fail against the v0.3 candidate at 9a3cafb.
"""

import argparse
import copy
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import xao_reader as xr

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURE = os.path.join(SKILL_DIR, "fixtures", "proposal-74-logs.json")
CONFIG = xr.load_config(os.path.join(SKILL_DIR, "config.json"))

TOPIC = CONFIG["votecast_topic"]
IMPL = CONFIG["implementation_address"]
CREATOR = CONFIG["creator_address"]
CONTRACT = "0xF303A62400DfA0d1e3F6e678a6Fb7D9a9c7dCA0C"
OTHER = "0x1111111111111111111111111111111111111111"
PROPOSAL_ID = "f93dcdf8-07e3-44c5-a0ee-c3032bb35cc3"
VOTER = "0x2222222222222222222222222222222222222222"
# A synthetic classic address: the base58 encoding of account ID
# 0x0000000000000000000000000000000000000001. Encoding mathematics
# only; it belongs to no member.
SYNTH_CLASSIC = "rrrrrrrrrrrrrrrrrrrrBZbvji"
SYNTH_ACCOUNT_ID = "0x0000000000000000000000000000000000000001"
GENESIS_CLASSIC = "r9cZA1mLK5R5Am25ArfXFmqgNwjZgnfk59"
GENESIS_ACCOUNT_ID = "0x5e7b112523f68d2f5e879db4eac51c6698a69304"


def load_fixture_items():
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        return json.load(fh)["items"]


def vote_data(support, weight_raw, proposal_id, string_pad_byte="00"):
    raw = proposal_id.encode("utf-8")
    pad_len = (32 - len(raw) % 32) % 32
    words = [0x60, support, weight_raw, len(raw)]
    return ("0x" + "".join(f"{w:064x}" for w in words)
            + raw.hex() + string_pad_byte * pad_len)


def make_vote_item(voter=VOTER, support=0, weight_raw=10 ** 18,
                   proposal_id=PROPOSAL_ID,
                   ts="2026-01-05T10:00:00.000000Z", tx=None, index=0,
                   contract=CONTRACT, block=1000):
    """A canonical Blockscout-shaped VoteCast log item."""
    return {
        "address": {"hash": contract},
        "block_number": block,
        "block_timestamp": ts,
        "data": vote_data(support, weight_raw, proposal_id),
        "index": index,
        "topics": [TOPIC, "0x" + "0" * 24 + voter[2:].lower(), None, None],
        "transaction_hash": tx or ("0x" + "ab" * 32),
    }


def creation_item(contract=CONTRACT, impls="default",
                  ts="2026-01-05T09:00:00.000000Z", creator=CREATOR,
                  record_type="create2", success=True):
    created = {"hash": contract}
    if impls == "default":
        created["implementations"] = [{"address_hash": IMPL}]
    elif impls == "empty":
        created["implementations"] = []
    elif impls == "wrong":
        created["implementations"] = [{"address_hash": OTHER}]
    elif impls == "missing":
        pass
    return {"created_contract": created, "timestamp": ts,
            "block_number": 900, "from": {"hash": creator},
            "type": record_type, "success": success,
            "error": None if success else "execution reverted"}


def page(items, npp=None, include_npp=True):
    out = {"items": items}
    if include_npp:
        out["next_page_params"] = npp
    return out


class FakeHTTP:
    """Dispatch http_get_json by URL marker, or serve queued pages."""

    def __init__(self, routes=None, queue=None):
        self.routes = routes or {}
        self.queue = list(queue) if queue is not None else None
        self.calls = []

    def __call__(self, url, source):
        self.calls.append(url)
        if self.queue is not None:
            item = self.queue.pop(0) if len(self.queue) > 1 \
                else self.queue[0]
            if isinstance(item, Exception):
                raise item
            return item
        for marker, response in self.routes.items():
            if marker in url:
                if isinstance(response, Exception):
                    raise response
                return response
        raise AssertionError(f"unexpected URL {url}")


def patched_http(fake):
    return mock.patch.object(xr, "http_get_json", fake)


def patched_chain():
    return mock.patch.object(xr, "check_chain_id",
                             lambda cfg: CONFIG["chain_id"], create=True)


def standard_routes(log_items, creation_items=None):
    return {
        "/internal-transactions": page(
            creation_items if creation_items is not None
            else [creation_item()]),
        "/logs": page(log_items),
    }


# ------------------------------------------------------------ golden


class TestGoldenFixture(unittest.TestCase):
    """The golden aggregate survives sanitization: 24 / 45,993."""

    def setUp(self):
        self.items = load_fixture_items()
        self.votes = xr.decode_logs(self.items, CONFIG, CONTRACT)

    def test_vote_count(self):
        self.assertEqual(len(self.votes), 24)

    def test_support_zero_total_is_45993(self):
        raw = sum(int(v["weight_raw"]) for v in self.votes
                  if v["support"] == 0)
        self.assertEqual(raw, 45993 * 10 ** 18)

    def test_all_votes_support_zero(self):
        self.assertTrue(all(v["support"] == 0 for v in self.votes))

    def test_proposal_id(self):
        self.assertEqual({v["proposal_id"] for v in self.votes},
                         {PROPOSAL_ID})

    def test_aggregate(self):
        tally = xr.aggregate_votes(CONTRACT, self.votes, CONFIG)
        self.assertEqual(tally["vote_count"], 24)
        self.assertEqual(tally["total_weight_raw"],
                         str(45993 * 10 ** 18))
        self.assertEqual(tally["total_weight"], "45993")
        self.assertEqual(tally["proposal_id"], PROPOSAL_ID)
        self.assertEqual(len(tally["by_support"]), 1)
        row = tally["by_support"][0]
        self.assertEqual(row["support"], 0)
        self.assertEqual(row["support_label"], "YES")
        self.assertEqual(row["total_weight"], "45993")
        stamps = [v["timestamp"] for v in self.votes]
        self.assertEqual(tally["first_vote_at"], min(stamps))
        self.assertEqual(tally["last_vote_at"], max(stamps))

    def test_weights_are_exact_strings(self):
        for vote in self.votes:
            self.assertIsInstance(vote["weight"], str)
            self.assertEqual(int(vote["weight_raw"]),
                             int(float(vote["weight"]) * 10 ** 18)
                             if "." in vote["weight"] else
                             int(vote["weight"]) * 10 ** 18)

    def test_non_votecast_events_are_skipped(self):
        others = [it for it in self.items
                  if not xr.is_votecast(it, CONFIG)]
        self.assertEqual(len(others), 3)
        self.assertEqual(xr.decode_logs(others, CONFIG, CONTRACT), [])


# ------------------------------------------------- encoding mathematics


class TestEncodingMath(unittest.TestCase):
    """Base58 conversion mathematics. These tests pin an encoding,
    not an identity: no command path uses the conversion to answer
    a vote question (F1). Vectors are non-identifying."""

    def test_genesis_vector(self):
        self.assertEqual(
            xr.xrpl_address_to_account_id(GENESIS_CLASSIC),
            GENESIS_ACCOUNT_ID)

    def test_synthetic_vector(self):
        self.assertEqual(
            xr.xrpl_address_to_account_id(SYNTH_CLASSIC),
            SYNTH_ACCOUNT_ID)

    def test_round_trips(self):
        for address in (GENESIS_CLASSIC, SYNTH_CLASSIC):
            account_id = xr.xrpl_address_to_account_id(address)
            self.assertEqual(
                xr.account_id_to_xrpl_address(account_id), address)

    def test_bad_checksum_rejected(self):
        bad = SYNTH_CLASSIC[:-1] + (
            "2" if SYNTH_CLASSIC[-1] != "2" else "3")
        with self.assertRaises(ValueError):
            xr.xrpl_address_to_account_id(bad)


# ------------------------------------------------------------ F1 verify


class TestVerifyIdentity(unittest.TestCase):
    """F1: no automatic conversion in the vote-verification path."""

    def run_verify(self, address, contract=CONTRACT, log_items=None):
        fake = FakeHTTP(routes=standard_routes(
            log_items if log_items is not None else [make_vote_item()]))
        args = argparse.Namespace(address=address, contract=contract)
        with patched_http(fake), patched_chain():
            return xr.cmd_verify(CONFIG, args)

    def test_classic_address_returns_mapping_unavailable(self):
        # A vote sits under the account ID the classic address
        # encodes to. The answer must still be mapping-unavailable:
        # the conversion is not a DAO identity mapping.
        item = make_vote_item(voter=SYNTH_ACCOUNT_ID)
        out, _summary = self.run_verify(SYNTH_CLASSIC, log_items=[item])
        self.assertEqual(out["status"], "mapping-unavailable")
        self.assertNotIn("voted", out)
        self.assertNotIn("votes", out)

    def test_supplied_sidechain_address_found_with_unverified_note(self):
        out, _summary = self.run_verify(VOTER)
        self.assertTrue(out["voted"])
        self.assertEqual(out["address_ownership"], "unverified")
        self.assertIn("unverified", out["ownership_note"])
        self.assertEqual(len(out["votes"]), 1)
        self.assertFalse(out["ambiguous"])

    def test_supplied_sidechain_address_not_found(self):
        out, _summary = self.run_verify(OTHER)
        self.assertFalse(out["voted"])
        self.assertEqual(out["matches"], 0)
        self.assertEqual(out["address_ownership"], "unverified")

    def test_multiple_matches_reported_as_ambiguous(self):
        items = [make_vote_item(tx="0x" + "01" * 32, index=0),
                 make_vote_item(tx="0x" + "02" * 32, index=1,
                                ts="2026-01-05T11:00:00.000000Z")]
        out, _summary = self.run_verify(VOTER, log_items=items)
        self.assertEqual(out["matches"], 2)
        self.assertTrue(out["ambiguous"])
        self.assertEqual(len(out["votes"]), 2)

    def test_verify_output_carries_inference_note(self):
        out, _summary = self.run_verify(VOTER)
        self.assertEqual(out["support_labels_note"],
                         CONFIG["support_labels_note"])
        out2, _s2 = self.run_verify(SYNTH_CLASSIC)
        self.assertEqual(out2["support_labels_note"],
                         CONFIG["support_labels_note"])


# ------------------------------------------------------- F2 admission


class TestProposalAdmission(unittest.TestCase):
    """F2: only the validated proposal set may be read as proposals."""

    def enumerate_with(self, creation_items):
        fake = FakeHTTP(routes={
            "/internal-transactions": page(creation_items)})
        with patched_http(fake), patched_chain():
            return xr.enumerate_proposals(CONFIG)

    def test_missing_implementation_evidence_admits_nothing(self):
        self.assertEqual(
            self.enumerate_with([creation_item(impls="missing")]), [])

    def test_empty_implementation_list_admits_nothing(self):
        self.assertEqual(
            self.enumerate_with([creation_item(impls="empty")]), [])

    def test_wrong_implementation_admits_nothing(self):
        self.assertEqual(
            self.enumerate_with([creation_item(impls="wrong")]), [])

    def test_matching_implementation_admitted(self):
        rows = self.enumerate_with([creation_item()])
        self.assertEqual([r["contract"] for r in rows], [CONTRACT])

    def test_tally_refuses_a_contract_outside_the_set(self):
        fake = FakeHTTP(routes=standard_routes([make_vote_item()]))
        args = argparse.Namespace(contract=OTHER)
        with patched_http(fake), patched_chain():
            with self.assertRaises(xr.ReaderError) as ctx:
                xr.cmd_tally(CONFIG, args)
        self.assertEqual(ctx.exception.code, "not-a-xao-proposal")

    def test_verify_refuses_a_contract_outside_the_set(self):
        fake = FakeHTTP(routes=standard_routes([make_vote_item()]))
        args = argparse.Namespace(address=VOTER, contract=OTHER)
        with patched_http(fake), patched_chain():
            with self.assertRaises(xr.ReaderError) as ctx:
                xr.cmd_verify(CONFIG, args)
        self.assertEqual(ctx.exception.code, "not-a-xao-proposal")

    def test_tally_inside_the_set_still_works(self):
        fake = FakeHTTP(routes=standard_routes([make_vote_item()]))
        args = argparse.Namespace(contract=CONTRACT)
        with patched_http(fake), patched_chain():
            out, _summary = xr.cmd_tally(CONFIG, args)
        self.assertEqual(out["vote_count"], 1)
        self.assertEqual(out["source_coverage"]["observed_block_max"],
                         1000)


# ------------------------------------------------------- F3 pagination


class TestPaginationIntegrity(unittest.TestCase):
    """F3: the page schema is validated; partial reads fail."""

    def fetch(self, pages):
        fake = FakeHTTP(queue=pages)
        with patched_http(fake):
            return xr.fetch_all_pages(CONFIG, "/addresses/x/logs",
                                      "test source")

    def entry(self, block=5):
        return {"block_number": block}

    def test_null_cursor_completes(self):
        items, cov = self.fetch([page([self.entry()], npp=None)])
        self.assertEqual(len(items), 1)
        self.assertEqual(cov["pages"], 1)
        self.assertEqual(cov["observed_block_min"], 5)
        self.assertEqual(cov["observed_block_max"], 5)

    def test_missing_cursor_fails(self):
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], include_npp=False)])

    def test_false_cursor_fails(self):
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], npp=False)])

    def test_empty_object_cursor_fails(self):
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], npp={})])

    def test_repeated_cursor_fails(self):
        cursor = {"block_number": 5, "index": 0}
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], npp=cursor),
                        page([self.entry()], npp=cursor)])

    def test_two_pages_complete_with_coverage(self):
        cursor = {"block_number": 9, "index": 0}
        items, cov = self.fetch([
            page([self.entry(block=3)], npp=cursor),
            page([self.entry(block=9)], npp=None)])
        self.assertEqual(len(items), 2)
        self.assertEqual(cov["pages"], 2)
        self.assertEqual(cov["observed_block_min"], 3)
        self.assertEqual(cov["observed_block_max"], 9)

    def test_non_object_entry_fails_with_structured_error(self):
        with self.assertRaises(xr.SourceError):
            self.fetch([page(["not-an-object"], npp=None)])


class TestEventDeduplication(unittest.TestCase):
    """F3: a duplicate event identity counts once."""

    def test_duplicate_in_one_list_counts_once(self):
        item = make_vote_item()
        votes = xr.decode_logs([item, copy.deepcopy(item)],
                               CONFIG, CONTRACT)
        self.assertEqual(len(votes), 1)

    def test_duplicate_across_pages_counts_once(self):
        item = make_vote_item()
        cursor = {"block_number": 1000, "index": 0}
        fake = FakeHTTP(queue=[page([item], npp=cursor),
                               page([copy.deepcopy(item)], npp=None)])
        with patched_http(fake):
            items, _cov = xr.fetch_logs(CONFIG, CONTRACT)
        votes = xr.decode_logs(items, CONFIG, CONTRACT)
        self.assertEqual(len(votes), 1)


# --------------------------------------------------------- F4 decoding


class TestStrictDecoding(unittest.TestCase):
    """F4: malformed records fail the decode; nothing is skipped
    silently and nothing malformed is accepted."""

    def setUp(self):
        self.one = make_vote_item()

    def assert_decode_fails(self, item):
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([item], CONFIG, CONTRACT)

    def test_missing_topics_field_fails(self):
        bad = copy.deepcopy(self.one)
        del bad["topics"]
        self.assert_decode_fails(bad)

    def test_non_object_entry_fails_structured(self):
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs(["junk-entry"], CONFIG, CONTRACT)

    def test_nonzero_address_padding_fails(self):
        bad = copy.deepcopy(self.one)
        bad["topics"][1] = "0x" + "0" * 23 + "1" + VOTER[2:]
        self.assert_decode_fails(bad)

    def test_wrong_emitting_contract_fails(self):
        bad = copy.deepcopy(self.one)
        bad["address"] = {"hash": OTHER}
        self.assert_decode_fails(bad)

    def test_additional_indexed_topic_fails(self):
        bad = copy.deepcopy(self.one)
        bad["topics"] = [TOPIC, bad["topics"][1], "0x" + "00" * 32]
        self.assert_decode_fails(bad)

    def test_trailing_abi_data_fails(self):
        bad = copy.deepcopy(self.one)
        bad["data"] = bad["data"] + "00" * 32
        self.assert_decode_fails(bad)

    def test_nonzero_string_padding_fails(self):
        bad = copy.deepcopy(self.one)
        bad["data"] = vote_data(0, 10 ** 18, PROPOSAL_ID,
                                string_pad_byte="00")[:-2] + "01"
        self.assert_decode_fails(bad)

    def test_missing_timestamp_fails(self):
        bad = copy.deepcopy(self.one)
        del bad["block_timestamp"]
        self.assert_decode_fails(bad)

    def test_conflicting_proposal_uuids_fail(self):
        other = make_vote_item(
            proposal_id="12345678-1234-1234-1234-1234567890ab",
            tx="0x" + "cd" * 32, index=1)
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([self.one, other], CONFIG, CONTRACT)

    def test_wrong_string_offset_still_fails(self):
        bad = copy.deepcopy(self.one)
        data = bad["data"][2:]
        bad["data"] = "0x" + f"{0x40:064x}" + data[64:]
        self.assert_decode_fails(bad)

    def test_truncated_data_still_fails(self):
        bad = copy.deepcopy(self.one)
        bad["data"] = bad["data"][:2 + 64 * 2]
        self.assert_decode_fails(bad)

    def test_missing_voter_topic_still_fails(self):
        bad = copy.deepcopy(self.one)
        bad["topics"] = [TOPIC]
        self.assert_decode_fails(bad)

    def test_support_above_uint8_fails(self):
        bad = make_vote_item(support=256)
        self.assert_decode_fails(bad)


# ------------------------------------------------------------- F6 exact


class TestExactWeights(unittest.TestCase):
    """F6: integer arithmetic end to end; exact string output."""

    def test_precision_vector(self):
        vote = xr.decode_logs(
            [make_vote_item(weight_raw=123456789012345678)],
            CONFIG, CONTRACT)[0]
        self.assertEqual(vote["weight_raw"], "123456789012345678")
        self.assertEqual(vote["weight"], "0.123456789012345678")

    def test_large_weight_exact(self):
        raw = 2 ** 200 + 12345
        vote = xr.decode_logs([make_vote_item(weight_raw=raw)],
                              CONFIG, CONTRACT)[0]
        whole, frac = divmod(raw, 10 ** 18)
        expected = str(whole) if frac == 0 else \
            f"{whole}.{frac:018d}".rstrip("0")
        self.assertEqual(vote["weight"], expected)
        self.assertEqual(vote["weight_raw"], str(raw))

    def test_whole_weight_has_no_fraction(self):
        self.assertEqual(xr.format_weight(45993 * 10 ** 18), "45993")
        self.assertEqual(xr.format_weight(15 * 10 ** 17), "1.5")
        self.assertEqual(xr.format_weight(0), "0")


# ------------------------------------------------------------- F7 labels


class TestSupportLabels(unittest.TestCase):
    """F7: raw values preserved; only support 0 is labelled; other
    values are unknown; totals are event totals."""

    def test_support_one_is_unknown(self):
        vote = xr.decode_logs([make_vote_item(support=1)],
                              CONFIG, CONTRACT)[0]
        self.assertEqual(vote["support"], 1)
        self.assertEqual(vote["support_label"], "unknown")

    def test_support_zero_labelled_yes_with_note(self):
        tally = xr.aggregate_votes(
            CONTRACT, xr.decode_logs([make_vote_item()], CONFIG,
                                     CONTRACT), CONFIG)
        self.assertEqual(tally["by_support"][0]["support_label"],
                         "YES")
        self.assertIn("inference", tally["support_labels_note"])

    def test_tally_rows_keep_raw_and_unknown(self):
        items = [make_vote_item(support=1, tx="0x" + "03" * 32,
                                index=3)]
        tally = xr.aggregate_votes(
            CONTRACT, xr.decode_logs(items, CONFIG, CONTRACT),
            CONFIG)
        row = tally["by_support"][0]
        self.assertEqual(row["support"], 1)
        self.assertEqual(row["support_label"], "unknown")


# ------------------------------------------------------------- watch


class TestWatch(unittest.TestCase):
    KNOWN = {
        CONTRACT: "2026-01-05T09:00:00.000000Z",
        "0xaA18E55bED1017dAfD2bd2a0CadbA167CE32BfdD":
            "2026-01-04T09:00:00.000000Z",
    }
    CURRENT = [
        {"contract": CONTRACT, "created_at": "2026-01-05T09:00:00.000000Z"},
        {"contract": "0xaA18E55bED1017dAfD2bd2a0CadbA167CE32BfdD",
         "created_at": "2026-01-04T09:00:00.000000Z"},
        {"contract": OTHER, "created_at": "2026-01-06T09:00:00.000000Z"},
    ]

    def test_exactly_one_new_contract(self):
        new = xr.diff_new_contracts(self.KNOWN, self.CURRENT)
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0]["contract"], OTHER)

    def test_unchanged_set_yields_nothing(self):
        self.assertEqual(
            xr.diff_new_contracts(self.KNOWN, self.CURRENT[:2]), [])

    def test_state_file_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            self.assertEqual(xr.load_watch_state(path), {})
            xr.save_watch_state(path, dict(self.KNOWN))
            self.assertEqual(xr.load_watch_state(path), self.KNOWN)

    def test_state_save_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            xr.save_watch_state(path, dict(self.KNOWN))
            self.assertEqual(os.listdir(tmp), ["state.json"])

    def test_state_save_refuses_symlink_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.join(tmp, "real.json")
            link = os.path.join(tmp, "link.json")
            with open(real, "w", encoding="utf-8") as fh:
                fh.write("{}")
            os.symlink(real, link)
            with self.assertRaises(xr.ReaderError):
                xr.save_watch_state(link, dict(self.KNOWN))
            with open(real, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "{}")

    def test_state_save_refuses_missing_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nope", "state.json")
            with self.assertRaises(xr.ReaderError):
                xr.save_watch_state(path, dict(self.KNOWN))

    def test_state_save_refuses_directory_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(xr.ReaderError):
                xr.save_watch_state(tmp, dict(self.KNOWN))

    def test_failed_read_preserves_previous_state(self):
        # F3: an incomplete enumeration (missing cursor) must not
        # commit a new observation over the previous state.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            xr.save_watch_state(path, dict(self.KNOWN))
            with open(path, "rb") as fh:
                before = fh.read()
            fake = FakeHTTP(routes={
                "/internal-transactions": page([creation_item()],
                                               include_npp=False)})
            args = argparse.Namespace(state=path)
            with patched_http(fake), patched_chain():
                with self.assertRaises(xr.SourceError):
                    xr.cmd_watch(CONFIG, args)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), before)

    def test_successful_watch_reports_and_saves(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            fake = FakeHTTP(routes={
                "/internal-transactions": page([creation_item()])})
            args = argparse.Namespace(state=path)
            with patched_http(fake), patched_chain():
                out, _summary = xr.cmd_watch(CONFIG, args)
            self.assertEqual(out["new_count"], 1)
            self.assertEqual(out["total_contracts"], 1)
            with patched_http(fake), patched_chain():
                out2, _s2 = xr.cmd_watch(CONFIG, args)
            self.assertEqual(out2["new_count"], 0)


# ------------------------------------------- F2 provenance (round 2)


class TestCreationProvenance(unittest.TestCase):
    """F2 remainder: enumeration validates who created a
    contract, that the creation succeeded, and that the
    evidence is consistent. These fail on 9d7fb12, which
    checked the implementation only."""

    def enumerate_with(self, creation_items):
        fake = FakeHTTP(routes={
            "/internal-transactions": page(creation_items)})
        with patched_http(fake), patched_chain():
            return xr.enumerate_proposals(CONFIG)

    def test_wrong_creator_with_matching_implementation_refused(self):
        # SOL's exact case: a different creator, matching
        # implementation evidence, a successful creation.
        rows = self.enumerate_with([creation_item(creator=OTHER)])
        self.assertEqual(rows, [])

    def test_failed_creation_admits_nothing(self):
        rows = self.enumerate_with([creation_item(success=False)])
        self.assertEqual(rows, [])

    def test_non_creation_record_admits_nothing(self):
        rows = self.enumerate_with(
            [creation_item(record_type="call")])
        self.assertEqual(rows, [])

    def test_malformed_contract_hash_refuses(self):
        bad = creation_item()
        bad["created_contract"]["hash"] = "0x1234"
        with self.assertRaises(xr.SourceError):
            self.enumerate_with([bad])

    def test_malformed_implementation_hash_refuses(self):
        bad = creation_item()
        bad["created_contract"]["implementations"] = [
            {"address_hash": "0x" + "zz" * 20}]
        with self.assertRaises(xr.SourceError):
            self.enumerate_with([bad])

    def test_contradictory_implementation_evidence_refuses(self):
        with self.assertRaises(xr.SourceError):
            self.enumerate_with(
                [creation_item(), creation_item(impls="wrong")])

    def test_contradictory_creator_evidence_refuses(self):
        with self.assertRaises(xr.SourceError):
            self.enumerate_with(
                [creation_item(), creation_item(creator=OTHER)])

    def test_malformed_creation_timestamp_refuses(self):
        with self.assertRaises(xr.SourceError):
            self.enumerate_with(
                [creation_item(ts=12345), creation_item()])


# --------------------------------- F3 duplicates and cursors (round 2)


class TestConflictingDuplicates(unittest.TestCase):
    """F3 remainder: an exact duplicate counts once; a
    conflicting duplicate - same identity, any differing
    field - fails the read in either page order."""

    def test_conflicting_weight_same_identity_fails(self):
        first = make_vote_item(weight_raw=10 ** 18)
        second = make_vote_item(weight_raw=2 * 10 ** 18)
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([first, second], CONFIG, CONTRACT)
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([second, first], CONFIG, CONTRACT)

    def test_conflicting_uuid_same_identity_fails(self):
        first = make_vote_item()
        second = make_vote_item(
            proposal_id="12345678-1234-1234-1234-1234567890ab")
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([first, second], CONFIG, CONTRACT)

    def test_conflicting_timestamp_same_identity_fails(self):
        first = make_vote_item()
        second = make_vote_item(ts="2026-01-05T12:00:00.000000Z")
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([first, second], CONFIG, CONTRACT)


class TestCursorSchema(unittest.TestCase):
    """F3 remainder: cursor contents are validated against the
    supported schema, and coverage is labelled as observed."""

    def fetch(self, pages):
        fake = FakeHTTP(queue=pages)
        with patched_http(fake):
            return xr.fetch_all_pages(CONFIG, "/addresses/x/logs",
                                      "test source")

    def entry(self, block=5):
        return {"block_number": block}

    def test_nested_object_cursor_value_fails(self):
        cursor = {"block_number": {"nested": 1}}
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], npp=cursor),
                        page([self.entry()], npp=None)])

    def test_unknown_cursor_key_fails(self):
        cursor = {"block_number": 5, "surprise": 1}
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], npp=cursor),
                        page([self.entry()], npp=None)])

    def test_boolean_cursor_value_fails(self):
        cursor = {"block_number": True}
        with self.assertRaises(xr.SourceError):
            self.fetch([page([self.entry()], npp=cursor),
                        page([self.entry()], npp=None)])

    def test_coverage_is_labelled_observed_range(self):
        _items, cov = self.fetch([page([self.entry()], npp=None)])
        self.assertEqual(cov["observed_block_min"], 5)
        self.assertEqual(cov["observed_block_max"], 5)
        self.assertNotIn("block_min", cov)
        self.assertIn("does not establish", cov["coverage_note"])


class TestVerifyNegativeQualification(unittest.TestCase):
    """F3 remainder: a negative verify result is qualified to
    the completed explorer response, never an unqualified
    claim that the address did not vote."""

    def test_negative_is_qualified(self):
        fake = FakeHTTP(routes=standard_routes([make_vote_item()]))
        args = argparse.Namespace(address=OTHER, contract=CONTRACT)
        with patched_http(fake), patched_chain():
            out, summary = xr.cmd_verify(CONFIG, args)
        self.assertFalse(out["voted"])
        self.assertEqual(out["result_scope"],
                         "completed-explorer-response")
        phrase = "no matching vote found in the completed " \
                 "explorer response"
        self.assertIn(phrase, out["negative_result_note"].lower())
        self.assertIn(phrase, summary.lower())


# --------------------------------------- F4 strict hex layer (round 2)


def replace_data_word(item, word_index, word_text):
    data = item["data"][2:]
    start = word_index * 64
    item["data"] = "0x" + data[:start] + word_text \
        + data[start + 64:]
    return item


class TestStrictHexLayer(unittest.TestCase):
    """F4 remainder: raw source text is validated as canonical
    hex before any numeric conversion. Python's int(text, 16)
    accepts signs and underscores; the strict layer refuses
    them. Every test fails on 9d7fb12."""

    def setUp(self):
        self.one = make_vote_item()

    def assert_decode_fails(self, item):
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([item], CONFIG, CONTRACT)

    def test_negative_weight_word_refused(self):
        bad = replace_data_word(copy.deepcopy(self.one), 2,
                                "-" + "0" * 62 + "1")
        self.assert_decode_fails(bad)

    def test_negative_support_word_refused(self):
        bad = replace_data_word(copy.deepcopy(self.one), 1,
                                "-" + "0" * 62 + "1")
        self.assert_decode_fails(bad)

    def test_underscore_in_weight_word_refused(self):
        word = f"{10 ** 18:064x}"
        bad = replace_data_word(copy.deepcopy(self.one), 2,
                                word[:10] + "_" + word[11:])
        self.assert_decode_fails(bad)

    def test_malformed_signature_topic_refused(self):
        bad = copy.deepcopy(self.one)
        bad["topics"][0] = "0x" + "zz" * 32
        self.assert_decode_fails(bad)
        # The other half of the distinction: a well-formed
        # topic for a different event is still skipped.
        other = copy.deepcopy(self.one)
        other["topics"][0] = "0x" + "11" * 32
        self.assertEqual(
            xr.decode_logs([other], CONFIG, CONTRACT), [])

    def test_short_signature_topic_refused(self):
        bad = copy.deepcopy(self.one)
        bad["topics"][0] = "0x1234"
        self.assert_decode_fails(bad)

    def test_invalid_transaction_hash_refused(self):
        bad = copy.deepcopy(self.one)
        bad["transaction_hash"] = "0x1234"
        self.assert_decode_fails(bad)

    def test_boolean_log_index_refused(self):
        bad = copy.deepcopy(self.one)
        bad["index"] = True
        self.assert_decode_fails(bad)

    def test_negative_log_index_refused(self):
        bad = copy.deepcopy(self.one)
        bad["index"] = -1
        self.assert_decode_fails(bad)

    def test_invalid_timestamp_refused(self):
        bad = copy.deepcopy(self.one)
        bad["block_timestamp"] = "not-a-timestamp"
        self.assert_decode_fails(bad)

    def test_non_uuid_proposal_id_refused(self):
        bad = make_vote_item(proposal_id="not-a-uuid")
        self.assert_decode_fails(bad)


class TestErrorBoundary(unittest.TestCase):
    """F4 remainder: transport failures reach the structured
    error boundary, never a traceback."""

    def test_invalid_utf8_response_is_structured_error(self):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"\xff\xfe\x00not utf-8"

        def fake_urlopen(req, timeout=None):
            return Resp()

        with mock.patch.object(xr.urllib.request, "urlopen",
                               fake_urlopen):
            with self.assertRaises(xr.SourceError):
                xr.http_get_json("https://example.invalid/x",
                                 "test source")


# ------------------------- round 3 (F3-A, F3-B, F4 remainder)


class TestIdentityConsistencyBeforeFilter(unittest.TestCase):
    """F3-A remainder: event identity consistency is checked
    for every record before the VoteCast filter, and the
    comparison includes the block hash and the canonical
    payload. An unrelated event must not conceal
    contradictory evidence about a VoteCast event. Every
    test fails on 9a3cafb, where unrelated events were
    skipped before the identity check and the fingerprint
    did not include the block hash. (The accepted behavior
    that a lone unrelated event is skipped is pinned by the
    earlier suites.)"""

    def unrelated_item(self, **kw):
        item = make_vote_item(**kw)
        item["topics"][0] = "0x" + "11" * 32
        return item

    def test_same_identity_different_block_hash_fails(self):
        first = make_vote_item()
        first["block_hash"] = "0x" + "cd" * 32
        second = make_vote_item()
        second["block_hash"] = "0x" + "ef" * 32
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([first, second], CONFIG, CONTRACT)
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([second, first], CONFIG, CONTRACT)

    def test_votecast_and_unrelated_same_identity_fails(self):
        vote = make_vote_item()
        other = self.unrelated_item()
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([vote, other], CONFIG, CONTRACT)
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([other, vote], CONFIG, CONTRACT)


class TestCursorRequestEquivalence(unittest.TestCase):
    """F3-B remainder: a repeated cursor is detected from
    its canonical request representation. Two JSON cursors
    that build the same request URL are the same cursor.
    Fails on 9a3cafb, where the repeat key was the raw JSON
    and the two forms below compared as different."""

    def test_request_equivalent_cursor_fails(self):
        pages = [
            page([{"block_number": 100}],
                 npp={"block_number": 100, "index": 2}),
            page([{"block_number": 99}],
                 npp={"block_number": "100", "index": "2"}),
            page([{"block_number": 98}], npp=None),
        ]
        fake = FakeHTTP(queue=pages)
        with patched_http(fake):
            with self.assertRaises(xr.SourceError):
                xr.fetch_all_pages(CONFIG, "/addresses/x/logs",
                                   "test source")


class TestFullStringValidation(unittest.TestCase):
    """F4 remainder: format validation is full-string. The
    old patterns used .match() with a $ anchor, which also
    matches just before a trailing newline, so an otherwise
    valid value followed by a newline was accepted. Every
    test fails on 9a3cafb."""

    def test_uuid_with_trailing_newline_refused(self):
        bad = make_vote_item(proposal_id=PROPOSAL_ID + "\n")
        with self.assertRaises(xr.DecodeError):
            xr.decode_logs([bad], CONFIG, CONTRACT)

    def test_chain_id_with_trailing_newline_refused(self):
        result = f"{CONFIG['chain_id']:#x}\n"

        def fake_post(url, payload, source):
            return {"result": result}

        with mock.patch.object(xr, "http_post_json", fake_post):
            with self.assertRaises(xr.SourceError):
                xr.check_chain_id(CONFIG)

    def test_hex_field_with_trailing_newline_refused(self):
        def err(message):
            return xr.DecodeError(message, contract=CONTRACT)

        with self.assertRaises(xr.DecodeError):
            xr.strict_hex_bytes("0x" + "ab" * 31 + "a\n",
                                "test field", err)


if __name__ == "__main__":
    unittest.main()