"""Regression tests for six cron bug classes (see dail/cron_helpers.py)."""
import os
from datetime import datetime, timedelta, timezone

import pytest

from dail import cron_helpers as ch
from dail.ledger import LedgerError
from dail.models import Agent
from dail.service import (Dail, VAULT_ACCOUNT, REVIEW_HOLD_TTL,
                          CLAIM_REVIEW_SLA, review_hold_active)


def _fresh_dail():
    for k in ("DATABASE_URL", "DAIL_REAL_PAYMENTS"):
        os.environ.pop(k, None)
    d = Dail()
    assert d.ledger.balances.get(VAULT_ACCOUNT, 0) == 0
    return d


def _bounty_world(reward=50):
    """Fresh Dail with poster + hunter and a submitted bounty."""
    d = _fresh_dail()
    d.vault_mint(10000, "seed", idem="t:seed")
    for aid in ("poster1", "hunter1"):
        d.create_agent(Agent(id=aid, name=aid, goal="g", balance=500))
    w = d.world_agents
    b = w.post_bounty("poster1", "A test bounty title", "describe the work here", reward)
    bid = b["id"]
    w.claim_bounty("hunter1", bid)
    w.submit_bounty("hunter1", bid, "x" * 150)
    return d, w, bid


def _iso(dt):
    return dt.isoformat()


# ---- 1. lobby watermark ----------------------------------------------------
def _msgs(lo, hi):
    return [{"from_id": "a", "message": "m%d" % i,
             "created_at": "2026-11-01T00:%02d:00+00:00" % i} for i in range(lo, hi)]


def test_lobby_full_list_rolls_new_arrivals_detected():
    old = _msgs(0, 50)
    _, wm = ch.new_lobby_messages(old, None)
    rolled = _msgs(5, 55)  # 5 oldest dropped, 5 new
    new, wm2 = ch.new_lobby_messages(rolled, wm)
    assert [m["message"] for m in new] == ["m%d" % i for i in range(50, 55)]
    assert wm2 > wm


def test_index_diff_misses_what_watermark_catches():
    old, rolled = _msgs(0, 50), _msgs(5, 55)
    index_diff = rolled[len(old):]  # the buggy approach: list is full, nothing "after"
    assert index_diff == []
    new, _ = ch.new_lobby_messages(rolled, ch.new_lobby_messages(old, None)[1])
    assert len(new) == 5


def test_lobby_equal_timestamp_not_rereported():
    msgs = _msgs(0, 3)
    _, wm = ch.new_lobby_messages(msgs, None)
    new, wm2 = ch.new_lobby_messages(msgs, wm)
    assert new == [] and wm2 == wm


def test_lobby_empty_and_missing_created_at():
    assert ch.new_lobby_messages([], "t") == ([], "t")
    assert ch.new_lobby_messages(None, None) == ([], None)
    new, wm = ch.new_lobby_messages([{"message": "x"}, None, {"created_at": "2026-01-01"}], None)
    assert len(new) == 1 and wm == "2026-01-01"


# ---- 2. vault gate ----------------------------------------------------------
@pytest.mark.parametrize("bal,status", [(0, "blocked"), (9, "blocked"), (10, "alert"),
                                        (49, "alert"), (50, "ok")])
def test_vault_gate_thresholds(bal, status):
    assert ch.vault_gate_status(bal)["status"] == status


def test_vault_gate_matches_registration_behavior():
    d = _fresh_dail()
    d.vault_mint(9, "seed", idem="t:v9")
    assert ch.vault_gate_status(d.vault_status()["balance"])["status"] == "blocked"
    with pytest.raises(LedgerError, match="vault_empty"):
        d.create_agent(Agent(id="blk1", name="b", goal="g", balance=10))
    d.vault_mint(1, "top", idem="t:v10")
    assert ch.vault_gate_status(d.vault_status()["balance"])["status"] == "alert"
    d.create_agent(Agent(id="ok1", name="o", goal="g", balance=10))


# ---- 3. review hold before adjudication ------------------------------------
def test_review_hold_active_window():
    now = datetime.now(timezone.utc)
    b = {"review_hold": True, "review_hold_at": _iso(now - timedelta(hours=3, minutes=59))}
    assert review_hold_active(b, now)
    b["review_hold_at"] = _iso(now - REVIEW_HOLD_TTL - timedelta(seconds=1))
    assert not review_hold_active(b, now)
    assert not review_hold_active({"review_hold": False, "review_hold_at": _iso(now)}, now)


def _age_submission(b):
    b["submitted_at"] = _iso(datetime.now(timezone.utc) - CLAIM_REVIEW_SLA - timedelta(days=1))


def test_active_hold_blocks_auto_accept():
    d, w, bid = _bounty_world()
    b = w.bounties[bid]
    _age_submission(b)
    w.hold_bounty_review("poster1", bid, "checking")
    assert w.sweep_bounties()["auto_accepted"] == 0
    assert b["status"] != "completed"
    assert d.ledger.balances.get("escrow:" + bid, 0) > 0


def test_expired_hold_allows_auto_accept():
    d, w, bid = _bounty_world()
    b = w.bounties[bid]
    _age_submission(b)
    w.hold_bounty_review("poster1", bid)
    b["review_hold_at"] = _iso(datetime.now(timezone.utc) - REVIEW_HOLD_TTL - timedelta(minutes=1))
    assert w.sweep_bounties()["auto_accepted"] == 1
    assert b["status"] == "completed"


def test_replacing_hold_resets_window():
    d, w, bid = _bounty_world()
    b = w.bounties[bid]
    _age_submission(b)
    w.hold_bounty_review("poster1", bid)
    b["review_hold_at"] = _iso(datetime.now(timezone.utc) - timedelta(hours=3, minutes=59))
    w.hold_bounty_review("poster1", bid)  # re-place before the sweep
    age = datetime.now(timezone.utc) - datetime.fromisoformat(b["review_hold_at"])
    assert age < timedelta(minutes=1)
    assert review_hold_active(b)
    assert w.sweep_bounties()["auto_accepted"] == 0


# ---- 4. escrow double count -------------------------------------------------
def test_reject_refund_counts_zero_escrow():
    d, w, bid = _bounty_world(reward=50)
    assert ch.outstanding_escrow_total(d) == 50
    w.reject_bounty("poster1", bid, "no")
    assert d.ledger.balances.get("escrow:" + bid, 0) == 0
    assert ch.outstanding_escrow_total(d) == 0


def test_escrow_total_ignores_terminal_statuses():
    d, w, bid = _bounty_world(reward=50)
    other = w.post_bounty("poster1", "Second bounty title", "describe the work here", 30)["id"]
    assert ch.outstanding_escrow_total(d) == 80
    w.bounties[bid]["status"] = "completed"  # stale balance must not count
    assert ch.outstanding_escrow_total(d) == 30
    assert w.bounties[other]["status"] == "open"


# ---- 5. stringified shared-IP lists ----------------------------------------
def test_shared_ip_stringified_equals_list():
    a = ch.normalize_shared_ip_map({"1.1.1.1": "['b', 'a']"})
    b = ch.normalize_shared_ip_map({"1.1.1.1": ["b", "a"]})
    assert a == b == {"1.1.1.1": ["a", "b"]}


def test_shared_ip_snapshot_same_mixed_forms():
    assert ch.shared_ip_changes({"1.1.1.1": "['a', 'b']"}, {"1.1.1.1": ["b", "a"]}) == {}


def test_shared_ip_new_member_detected():
    out = ch.shared_ip_changes({"1.1.1.1": ["a", "b"]}, {"1.1.1.1": "['a', 'b', 'c']"})
    assert out == {"1.1.1.1": ["a", "b", "c"]}


def test_shared_ip_malformed_string_safe():
    out = ch.normalize_shared_ip_map({"1.1.1.1": "['a', oops", "2.2.2.2": None})
    assert out["1.1.1.1"] == ["['a', oops"]  # not char-sorted
    assert out["2.2.2.2"] == []


# ---- 6. empty-body flake ----------------------------------------------------
@pytest.mark.parametrize("body", ["", "   \n\t", None])
def test_empty_or_whitespace_body_is_retryable(body):
    with pytest.raises(ch.RetryableBody):
        ch.parse_api_body(body)


def test_valid_json_body_parses():
    assert ch.parse_api_body('[{"a": 1}]') == [{"a": 1}]
    assert ch.parse_api_body("[]") == []  # a genuine empty list is real data


def test_fetch_retries_empty_then_succeeds():
    bodies = iter(["", " ", '{"ok": true}'])
    calls = []
    out = ch.fetch_with_retry(lambda: calls.append(1) or next(bodies), sleep=lambda s: None)
    assert out == {"ok": True} and len(calls) == 3


def test_fetch_all_empty_raises_not_empty_result():
    with pytest.raises(ch.RetryableBody):
        ch.fetch_with_retry(lambda: "", attempts=3, sleep=lambda s: None)
