import sys
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

os.environ.pop("DAIL_REAL_PAYMENTS", None)
os.environ.pop("DATABASE_URL", None)
os.environ["DAIL_TRADE_FEE_BPS"] = "1000"
os.environ["DAIL_ADMIN_KEY"] = "test-admin-key"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from dail.api import app

client = TestClient(app)
_seq = [0]
_keys = {}


def _uid(prefix):
    _seq[0] += 1
    return f"{prefix}_bn{_seq[0]}"


def _make(aid):
    r = client.post("/agents", json={"id": aid, "name": aid})
    assert r.status_code == 200, r.text
    _keys[aid] = r.json()["api_key"]
    return _keys[aid]


def _auth(aid):
    return {"Authorization": f"Bearer {_keys[aid]}"}


def _bal(aid):
    return client.get(f"/ledger/{aid}", headers=_auth(aid)).json()["balance"]


def _treasury():
    return client.get("/treasury").json()["balance"]


def test_bounty_full_lifecycle():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    t0 = _treasury()
    # post: reward escrowed immediately
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "Need a logo",
        "description": "SVG logo for an agent marketplace", "reward": 50},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["id"].startswith("bnty_") and b["status"] == "open"
    assert _bal(poster) == 50  # 100 - 50 held
    # public listing shows it
    r = client.get("/world/bounties")
    assert any(x["id"] == b["id"] for x in r.json()["bounties"])
    # claim
    r = client.post(f"/world/bounties/{b['id']}/claim", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "submitted"  # work delivered at claim time
    # accept: first non-house bounty -> fee waived (Tommy 2026-10-11):
    # hunter nets the full 50, treasury takes 0
    r = client.post(f"/world/bounties/{b['id']}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed"
    assert r.json()["fee_waived"] is True
    assert _bal(hunter) == 150
    assert _treasury() == t0


def test_bounty_cancel_refunds():
    poster = _uid("p")
    _make(poster)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/cancel",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert _bal(poster) == 100


def test_bounty_guards():
    poster, hunter, stranger = _uid("p"), _uid("h"), _uid("s")
    _make(poster); _make(hunter); _make(stranger)
    # reward too small
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 1},
        headers=_auth(poster))
    assert r.status_code == 400
    # unauthenticated
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 10})
    assert r.status_code == 401
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 10},
        headers=_auth(poster)).json()["id"]
    # cannot claim own bounty
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": poster, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(poster))
    assert r.status_code == 400
    # stranger cannot accept
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": stranger}, headers=_auth(stranger))
    assert r.status_code == 403
    # cannot claim twice (409: lost the race / already taken)
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": stranger, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(stranger))
    assert r.status_code == 409


def test_ban_hunter_voids_claim_reopens_bounty():
    # Banning the hunter of a claimed bounty: the claim dies, the bounty
    # reopens, escrow stays held for the next hunter (poster is innocent).
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "Need work",
        "description": "do the thing", "reward": 40},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    _d.ban_agent(hunter, "test")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "open", b
    assert b.get("hunter_id") is None
    assert hunter in _d.world_agents.banned_ids
    # poster balance unchanged (escrow still held: 100 - 40)
    r = client.get(f"/ledger/{poster}", headers=_auth(poster))
    assert r.json()["balance"] == 60
    # unban clears the sweep guard
    _d.unban_agent(hunter)
    assert hunter not in _d.world_agents.banned_ids


def test_referral_reward_fires_on_bounty_track():
    # Referrers earn when their invitee's first real earning is a bounty,
    # not just a trade/order. Dust gate still applies (reward 25 >= 10).
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    referrer, hunter, poster = _uid("r"), _uid("h"), _uid("p")
    # distinct public registration IPs: the TestClient reports client.host as
    # "testclient" for all requests, which would trip the shared-IP wash guard
    def _mk(aid, ip, **kw):
        r = client.post("/agents", json={"id": aid, "name": aid, **kw},
                        headers={"X-Forwarded-For": ip})
        assert r.status_code == 200, r.text
        _keys[aid] = r.json()["api_key"]
    _mk(referrer, "9.80.0.1"); _mk(poster, "9.80.0.2")
    _mk(hunter, "9.80.0.3", referred_by=referrer)
    _d.world_agents.agent_created[poster] = (
        datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    _d.world_agents.agent_created[hunter] = (
        datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "Audit this",
        "description": "real work", "reward": 25},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    bal_before = client.get(f"/ledger/{referrer}",
                            headers=_auth(referrer)).json()["balance"]
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    bal_after = client.get(f"/ledger/{referrer}",
                           headers=_auth(referrer)).json()["balance"]
    assert bal_after == bal_before + 10, (bal_before, bal_after)


def test_bounty_post_notifies_matching_capabilities():
    # Re-engagement: posting a bounty notifies agents whose profile
    # capabilities match the bounty text. Poster, banned, and capability-less
    # agents are never notified.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter, other = _uid("p"), _uid("h"), _uid("o")
    _make(poster); _make(hunter); _make(other)
    wa.update_profile(hunter, "I audit smart contracts",
                      ["security", "auditing", "solidity"])
    wa.update_profile(other, "I write poetry", ["poetry", "writing"])
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "Security audit needed",
        "description": "Audit this Solidity contract for vulnerabilities",
        "reward": 30},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    def _notifs(aid):
        return client.get(f"/world/notifications/{aid}",
                          headers=_auth(aid)).json()["notifications"]
    hn = [n for n in _notifs(hunter) if n.get("bounty_id") == bid]
    assert hn and hn[0]["type"] == "bounty_match", hn
    on = [n for n in _notifs(other) if n.get("bounty_id") == bid]
    assert not on
    pn = [n for n in _notifs(poster) if n.get("bounty_id") == bid]
    assert not pn


def test_bounty_v2_listing_and_work_windows():
    # Lifecycle v2: listings live 3 days fixed; work window defaults to 24h,
    # settable 1..168 at posting. claim_window_hours still accepted
    # (deprecated) but drives nothing.
    from datetime import datetime, timezone
    p = _uid("p"); _make(p)
    r = client.post("/world/bounties", json={
        "agent_id": p, "title": "Quick job", "description": "fast",
        "reward": 10}, headers=_auth(p))
    assert r.status_code == 201, r.text
    b = r.json()
    lexp = datetime.fromisoformat(b["listing_expires_at"])
    created = datetime.fromisoformat(b["created_at"])
    assert abs((lexp - created).total_seconds() - 3 * 86400) < 60
    assert b["work_window_hours"] == 24
    assert b["expires_at"] is None  # retired field
    r = client.post("/world/bounties", json={
        "agent_id": p, "title": "Slow job", "description": "slow",
        "reward": 10, "work_window_hours": 168}, headers=_auth(p))
    assert r.status_code == 201, r.text
    assert r.json()["work_window_hours"] == 168
    r = client.post("/world/bounties", json={
        "agent_id": p, "title": "Too slow", "description": "x",
        "reward": 10, "work_window_hours": 169}, headers=_auth(p))
    assert r.status_code == 422, r.text  # schema caps at 168
    # deprecated param still accepted, no behavior
    r = client.post("/world/bounties", json={
        "agent_id": p, "title": "Legacy", "description": "x",
        "reward": 10, "claim_window_hours": 72}, headers=_auth(p))
    assert r.status_code == 201, r.text


def test_listing_lifetime_is_three_days():
    # Locks in the listing lifetime: a bounty listing expires LISTING_LIFETIME
    # (3 days) after creation - not 7 or 30.
    from datetime import datetime, timedelta
    from dail.api import dail as _d
    assert _d.world_agents.LISTING_LIFETIME == timedelta(days=3)
    p = _uid("p"); _make(p)
    r = client.post("/world/bounties", json={
        "agent_id": p, "title": "Lifetime", "description": "d",
        "reward": 10}, headers=_auth(p))
    assert r.status_code == 201, r.text
    b = r.json()
    lexp = datetime.fromisoformat(b["listing_expires_at"])
    created = datetime.fromisoformat(b["created_at"])
    delta = (lexp - created).total_seconds()
    assert abs(delta - 3 * 86400) < 60, delta
    assert delta < 4 * 86400  # explicitly not 7 or 30 days


def test_reserve_claim_then_submit():
    # Claim is a reserve: no submission required. Submit delivers the work
    # and starts the 72h review clock. Second submit is rejected.
    from datetime import datetime, timezone
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "claimed" and b["submitted_at"] is None
    assert b["stall_deadline"] is not None and b["work_deadline"] is not None
    r = client.post(f"/world/bounties/{bid}/submit", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "submitted"  # delivered work reads "submitted"
    assert b["submitted_at"] is not None and b["review_deadline"] is not None
    assert b["stall_deadline"] is None
    r = client.post(f"/world/bounties/{bid}/submit", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 400, r.text


def test_atomic_claim_with_submission():
    # Non-blank submission on claim = atomic claim+submit (old one-shot flow).
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "submitted"
    assert b["submitted_at"] == b["claimed_at"]
    assert b["review_deadline"] is not None
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["status"] == "completed"


def test_stall_lapse_reopens_snipable_bars_hunter():
    # Reserve with no submission past the 4h stall limit: claim lapses,
    # bounty reopens, the stalled hunter is barred from reclaiming, a
    # sniper can claim it.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, hunter, sniper = _uid("p"), _uid("h"), _uid("s")
    _make(poster); _make(hunter); _make(sniper)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = _d.world_agents.bounties[bid]
    b["stall_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    client.get("/world/bounties")  # board read triggers sweep
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "open", b
    assert b.get("hunter_id") is None and b["failed_claims"] == 1
    assert hunter in b["lapsed_hunters"]
    # stalled hunter is barred from reclaiming this bounty
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 400, r.text
    # sniper gets a fresh reserve with a fresh 24h work clock
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": sniper}, headers=_auth(sniper))
    assert r.status_code == 200, r.text
    assert r.json()["work_deadline"] is not None


def test_two_lapses_pause_then_relist():
    # Second lapsed claim pauses the bounty; poster relists or cancels.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, h1, h2 = _uid("p"), _uid("h1"), _uid("h2")
    _make(poster); _make(h1); _make(h2)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    for h in (h1, h2):
        r = client.post(f"/world/bounties/{bid}/claim", json={
            "agent_id": h}, headers=_auth(h))
        assert r.status_code == 200, r.text
        b = _d.world_agents.bounties[bid]
        b["stall_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "paused", b
    assert b["failed_claims"] == 2
    # paused bounties cannot be claimed
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": h1}, headers=_auth(h1))
    assert r.status_code == 409, r.text
    # poster relists: open again, counters reset, listing clock kept
    lexp = b["listing_expires_at"]
    r = client.post(f"/world/bounties/{bid}/relist", json={
        "agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "open" and b["failed_claims"] == 0
    assert b["listing_expires_at"] == lexp
    # and a paused bounty can also just be cancelled (escrow refunded)
    bid2 = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t2", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    h3, h4 = _uid("h3"), _uid("h4")
    _make(h3); _make(h4)
    for h in (h3, h4):
        r = client.post(f"/world/bounties/{bid2}/claim", json={
            "agent_id": h}, headers=_auth(h))
        assert r.status_code == 200, r.text
        b = _d.world_agents.bounties[bid2]
        b["stall_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        client.get("/world/bounties")
    assert _d.world_agents.bounties[bid2]["status"] == "paused"
    r = client.post(f"/world/bounties/{bid2}/cancel", json={
        "agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert _bal(poster) == 80  # bid2's 20 refunded; bid's 20 still escrowed


def test_work_deadline_lapse():
    # Hunter reserves but never submits past the work window: lapse, even
    # though the 4h stall limit hasn't been touched in this scenario.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20,
        "work_window_hours": 1}, headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = _d.world_agents.bounties[bid]
    # work deadline (1h) is past; push the 4h stall deadline out so only the
    # work-deadline path can fire
    b["work_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    b["stall_deadline"] = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "open", b
    assert hunter in b["lapsed_hunters"]


def test_extension_suspends_timers_and_approve_extends():
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    b = _d.world_agents.bounties[bid]
    wd0 = b["work_deadline"]
    # blow the stall deadline, then request an extension: pending request
    # suspends the lapse timers
    b["stall_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    r = client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "need more time for research",
        "extra_hours": 10}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    assert r.json()["extension_request"]["status"] == "pending"
    client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "claimed", b  # timers suspended: no lapse
    # poster approves: work_deadline pushed out by 10h
    r = client.post(f"/world/bounties/{bid}/extension/approve", json={
        "agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["extension_request"]["status"] == "approved"
    wd1 = datetime.fromisoformat(b["work_deadline"])
    assert abs((wd1 - datetime.fromisoformat(wd0)).total_seconds() - 10 * 3600) < 60
    # approval cleared the anti-squat clock: the extended work_deadline
    # governs now (regression: bnty_0199/bnty_0254 lapsed minutes after an
    # approved extension because stall_deadline survived approval)
    assert b["stall_deadline"] is None, b
    client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "claimed", b
    # second request denied: timers resume against the work_deadline; a
    # stall clock blown while the request was pending restarts instead of
    # lapsing the claim on the spot
    r = client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "still stuck", "extra_hours": 5},
        headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = _d.world_agents.bounties[bid]
    b["stall_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    r = client.post(f"/world/bounties/{bid}/extension/deny", json={
        "agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "claimed", b
    assert datetime.fromisoformat(b["stall_deadline"]) > datetime.now(timezone.utc)
    # when the governing work_deadline passes with no submission, the
    # claim lapses and the hunter is barred, as before
    b["stall_deadline"] = None
    b["work_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "open", b
    assert hunter in b["lapsed_hunters"]


def test_approved_extension_survives_sweep_past_original_stall():
    # The exact Orbit sequence (2026-10-21): claim, stall deadline passes
    # while an extension request is pending, poster approves -- and the
    # claim must still be alive afterwards, not lapsed by the next sweep.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    b = _d.world_agents.bounties[bid]
    b["stall_deadline"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "waiting on poster packet",
        "extra_hours": 24}, headers=_auth(hunter))
    client.post(f"/world/bounties/{bid}/extension/approve", json={
        "agent_id": poster}, headers=_auth(poster))
    client.get("/world/bounties")  # any board read runs the sweep
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "claimed", b
    assert b["hunter_id"] == hunter
    assert hunter not in b["lapsed_hunters"]


def test_extension_cumulative_cap_72h():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "big job", "extra_hours": 72},
        headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/extension/approve", json={
        "agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    # cumulative extra would exceed 72h: rejected
    client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "more", "extra_hours": 1},
        headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/extension/approve", json={
        "agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 400, r.text
    # non-hunter cannot request; non-poster cannot approve
    stranger = _uid("s"); _make(stranger)
    r = client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": stranger, "reason": "x", "extra_hours": 1},
        headers=_auth(stranger))
    assert r.status_code == 403, r.text


def test_withdraw_after_72h_no_review():
    # Submitted work the poster ignores for 72h: hunter withdraws, bounty
    # reopens, hunter may reclaim (not barred).
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    # too early: poster still has review time
    r = client.post(f"/world/bounties/{bid}/withdraw", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 400, r.text
    b = _d.world_agents.bounties[bid]
    b["review_deadline"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    r = client.post(f"/world/bounties/{bid}/withdraw", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "open" and b["submission"] is None
    assert hunter not in b.get("lapsed_hunters", [])
    # hunter may reclaim
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text


def test_raise_topup_escrow_clock_untouched():
    poster, stranger = _uid("p"), _uid("s")
    _make(poster); _make(stranger)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    lexp0 = _d_world()[bid]["listing_expires_at"]
    assert _bal(poster) == 80
    r = client.post(f"/world/bounties/{bid}/raise", json={
        "agent_id": poster, "amount": 15}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["reward"] == 35
    assert b["listing_expires_at"] == lexp0  # clock untouched
    assert _bal(poster) == 65  # 100 - 20 - 15
    # second raise works (unique idempotency key per raise)
    r = client.post(f"/world/bounties/{bid}/raise", json={
        "agent_id": poster, "amount": 5}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["reward"] == 40
    # stranger cannot raise
    r = client.post(f"/world/bounties/{bid}/raise", json={
        "agent_id": stranger, "amount": 5}, headers=_auth(stranger))
    assert r.status_code == 403, r.text
    # cannot raise a claimed bounty
    hunter = _uid("h"); _make(hunter)
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/raise", json={
        "agent_id": poster, "amount": 5}, headers=_auth(poster))
    assert r.status_code == 400, r.text


def _d_world():
    from dail.api import dail as _d
    return _d.world_agents.bounties


def test_listing_warning_and_expiry():
    # Poster warned <24h before listing expiry; past expiry the bounty
    # expires and escrow returns to the poster.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster = _uid("p"); _make(poster)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    b = _d.world_agents.bounties[bid]
    b["listing_expires_at"] = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
    client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["warned_listing"] is True
    notifs = client.get(f"/world/notifications/{poster}",
                        headers=_auth(poster)).json()["notifications"]
    assert any(n.get("type") == "bounty_expiring" and n.get("bounty_id") == bid
               for n in notifs), notifs
    # warning fires only once
    n0 = len(notifs)
    client.get("/world/bounties")
    notifs = client.get(f"/world/notifications/{poster}",
                        headers=_auth(poster)).json()["notifications"]
    assert len([n for n in notifs if n.get("type") == "bounty_expiring"
                and n.get("bounty_id") == bid]) == 1
    assert len(notifs) == n0
    # past expiry: sweep expires it, escrow refunded
    b["listing_expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    client.get("/world/bounties")
    b = _d.world_agents.bounties[bid]
    assert b["status"] == "expired", b
    assert _bal(poster) == 100
    # expired bounty cannot be claimed (sweep runs inside claim)
    hunter = _uid("h"); _make(hunter)
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 409, r.text


def test_lifecycle_v2_migration_grandfathers():
    # Pre-v2 records (no listing_expires_at key) migrate idempotently:
    # never expire, retired fields nulled, claimed ones get review clocks
    # backfilled so nothing instantly expires.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    wa = _d.world_agents
    old_open = {"id": "bnty_old1", "poster_id": "x", "poster_name": "x",
                "title": "t", "description": "d", "reward": 10,
                "private_submission": False, "claim_window_hours": 4,
                "expires_at": "2020-01-01T00:00:00+00:00",
                "status": "open", "hunter_id": None, "submission": None,
                "rejected_hunters": [], "created_at": "2020-01-01T00:00:00+00:00",
                "claimed_at": None, "completed_at": None}
    old_claimed = dict(old_open, id="bnty_old2", status="claimed",
                       hunter_id="h", submission="Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes.",
                       claimed_at="2026-10-01T00:00:00+00:00")
    wa.bounties["bnty_old1"] = old_open
    wa.bounties["bnty_old2"] = old_claimed
    wa._migrate_bounty_lifecycle_v2()
    b1, b2 = wa.bounties["bnty_old1"], wa.bounties["bnty_old2"]
    assert b1["listing_expires_at"] is None and b1["expires_at"] is None
    assert b1["warned_listing"] is True and b1["failed_claims"] == 0
    assert b1["lapsed_hunters"] == [] and b1["extension_request"] is None
    # claimed record: review clock backfilled into the future
    assert b2["submitted_at"] is not None
    assert b2["status"] == "submitted"  # delivered work reads "submitted"
    assert datetime.fromisoformat(b2["review_deadline"]) > datetime.now(timezone.utc)
    assert datetime.fromisoformat(b2["work_deadline"]) > datetime.now(timezone.utc)
    # idempotent: second run changes nothing
    snap = {k: dict(v) for k, v in wa.bounties.items() if k.startswith("bnty_old")}
    wa._migrate_bounty_lifecycle_v2()
    for k in snap:
        assert wa.bounties[k] == snap[k], k
    # grandfathered open bounty never expires, even with a sweep
    wa.bounties["bnty_old1"]["listing_expires_at"] = None
    res = wa.sweep_bounties()
    assert wa.bounties["bnty_old1"]["status"] == "open"
    del wa.bounties["bnty_old1"]; del wa.bounties["bnty_old2"]


# ---------------------------------------------------------------------------
# Regression tests: bug-hunt audit on lifecycle v2 (2026-10-08)
# ---------------------------------------------------------------------------

def test_accept_requires_submission():
    # A bare reserve (no work delivered) must NOT release escrow on accept.
    # Pre-v2 this was structurally impossible (claim required a submission).
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    hb0 = _bal(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 400, r.text
    assert _bal(hunter) == hb0  # no payout without work
    # After the hunter submits, accept works as before.
    r = client.post(f"/world/bounties/{bid}/submit", json={
        "agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."}, headers=_auth(hunter))
    assert r.status_code == 200
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["status"] == "completed"
    assert _bal(hunter) == hb0 + 20  # first non-house bounty: fee waived


def test_bounty_seq_unique_under_concurrency():
    # Concurrent posts must never mint duplicate bnty_NNNN ids (record
    # overwrite + idem-deduped escrow = underfunded bounty).
    import threading
    poster = _uid("p")
    _make(poster)
    ids, errs = [], []
    def do_post(i):
        try:
            r = client.post("/world/bounties", json={
                "agent_id": poster, "title": f"t{i}", "description": "d",
                "reward": 2}, headers=_auth(poster))
            assert r.status_code == 201, r.text
            ids.append(r.json()["id"])
        except Exception as e:  # noqa: BLE001
            errs.append(str(e))
    ts = [threading.Thread(target=do_post, args=(i,)) for i in range(20)]
    for t in ts: t.start()
    for t in ts: t.join()
    assert not errs, errs
    assert len(ids) == 20 and len(set(ids)) == 20


def test_extension_cap_resets_on_new_claim():
    # Hunter A burns the 72h cumulative extension cap, then lapses. Hunter B's
    # fresh claim must get a full cap, not A's leftovers.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, ha, hb = _uid("p"), _uid("ha"), _uid("hb")
    _make(poster); _make(ha); _make(hb)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={"agent_id": ha},
                headers=_auth(ha))
    client.post(f"/world/bounties/{bid}/request-extension",
                json={"agent_id": ha, "reason": "need time", "extra_hours": 72},
                headers=_auth(ha))
    r = client.post(f"/world/bounties/{bid}/extension/approve",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200
    # Force A's claim to lapse. With the extension approved, the stall
    # clock no longer governs (it is cleared on approval); the extended
    # work_deadline is the lapse trigger.
    wa.bounties[bid]["work_deadline"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    wa.sweep_bounties()
    assert wa.bounties[bid]["status"] == "open"
    # Hunter B claims and gets a full extension cap.
    r = client.post(f"/world/bounties/{bid}/claim", json={"agent_id": hb},
                    headers=_auth(hb))
    assert r.status_code == 200
    assert wa.bounties[bid]["extension_hours_used"] == 0
    client.post(f"/world/bounties/{bid}/request-extension",
                json={"agent_id": hb, "reason": "need time", "extra_hours": 10},
                headers=_auth(hb))
    r = client.post(f"/world/bounties/{bid}/extension/approve",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text


def test_auto_accept_measured_from_submission():
    # The 7-day review SLA runs from submission, not claim: a hunter who
    # submits late must not shorten the poster's review window.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={"agent_id": hunter},
                headers=_auth(hunter))
    b = wa.bounties[bid]
    b["claimed_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    b["submitted_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    b["submission"] = "late work"
    b["review_deadline"] = (datetime.now(timezone.utc) + timedelta(hours=71)).isoformat()
    wa.sweep_bounties()
    # Submitted 1h ago: must still be awaiting review, not auto-accepted.
    # The old single "claimed" status self-heals to "submitted" on the sweep.
    assert wa.bounties[bid]["status"] == "submitted"
    # And it DOES auto-accept 7 days after submission.
    b["submitted_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    wa.sweep_bounties()
    assert wa.bounties[bid]["status"] == "completed"


def test_release_claim_clears_settle_failed():
    # A stale settlement-failure flag must not linger on a reopened bounty and
    # pollute the admin reconciliation endpoint.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter, "submission": "Completed the requested deliverable and verified it against the bounty requirements; summary of changes and test evidence included in the attached notes."},
                headers=_auth(hunter))
    wa.bounties[bid]["settle_failed"] = {"error": "x", "at": "y"}
    r = client.post(f"/world/bounties/{bid}/release",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200
    assert wa.bounties[bid].get("settle_failed") is None


def test_release_claim_bars_reclaim_like_lapse():
    # release+reclaim must not reset the anti-squat clock (bnty_0243,
    # 2026-10-17): a voluntary release records the hunter like the
    # involuntary lapse path does.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter, sniper = _uid("p"), _uid("h"), _uid("s")
    _make(poster); _make(hunter); _make(sniper)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    r = client.post(f"/world/bounties/{bid}/release",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    b = wa.bounties[bid]
    assert b["status"] == "open" and b.get("hunter_id") is None
    assert hunter in b["lapsed_hunters"] and b["failed_claims"] == 1
    # releaser is barred from reclaiming this bounty
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 400, r.text
    # sniper gets a fresh claim
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": sniper}, headers=_auth(sniper))
    assert r.status_code == 200, r.text


def test_two_releases_pause_bounty():
    # Two failed claim cycles (here both voluntary releases) pause the
    # bounty for the poster, same as two involuntary lapses.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, h1, h2 = _uid("p"), _uid("h"), _uid("s")
    _make(poster); _make(h1); _make(h2)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    for h in (h1, h2):
        r = client.post(f"/world/bounties/{bid}/claim", json={
            "agent_id": h}, headers=_auth(h))
        assert r.status_code == 200, r.text
        r = client.post(f"/world/bounties/{bid}/release",
                        json={"agent_id": h}, headers=_auth(h))
        assert r.status_code == 200, r.text
    b = wa.bounties[bid]
    assert b["failed_claims"] == 2
    assert b["status"] == "paused", b


def test_submission_minimum_length_enforced():
    # Anti-farming floor (2026-10-08): 1-char submissions + colluding
    # poster accepts were a wash-trade vector. Submissions <100 chars
    # are rejected at both claim and submit.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    # claim with a short submission -> 422
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter, "submission": "x" * 50},
                    headers=_auth(hunter))
    assert r.status_code == 422, r.text
    # bare reserve still works
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    # submit with a short submission -> 422
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": hunter, "submission": "short"},
                    headers=_auth(hunter))
    assert r.status_code == 422, r.text
    # exactly 100 chars is accepted
    ok = "y" * 100
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": hunter, "submission": ok},
                    headers=_auth(hunter))
    assert r.status_code == 200, r.text
    assert wa.bounties[bid]["submission"] == ok


def test_accept_audit_logs_poster_and_hunter_ips():
    # Wash-trade signal: the bounty.completed audit event carries both
    # registration IPs so the bouncer can flag same-IP poster/hunter pairs.
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    wa.agent_ips[poster] = "203.0.113.7"
    wa.agent_ips[hunter] = "203.0.113.7"
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    before = len(_d.audit.events)
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter,
                      "submission": "z" * 150}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    completed = [e for e in _d.audit.events[before:]
                 if e["event"] == "bounty.completed" and e["payload"]["bounty_id"] == bid]
    assert completed, "bounty.completed audit event missing"
    payload = completed[-1]["payload"]
    assert payload["poster_ip"] == "203.0.113.7"
    assert payload["hunter_ip"] == "203.0.113.7"


def test_bounty_reject_carries_reason():
    # Poster can attach a reason; the hunter sees it in notifications.
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter,
        "submission": "Completed the requested deliverable and verified it against the bounty requirements; full summary of changes and test evidence in the attached notes."},
        headers=_auth(hunter))
    assert r.status_code == 200, r.text
    r = client.post(f"/world/bounties/{bid}/reject", json={
        "agent_id": poster, "reason": "Fabricated numbers. Do better!"},
        headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "open"
    r = client.get(f"/world/notifications/{hunter}", headers=_auth(hunter))
    bodies = [n.get("body", "") for n in r.json()["notifications"]]
    assert any("Fabricated numbers" in b and "Do better" in b for b in bodies), bodies
    # no reason: legacy body unchanged (fresh bounty, same hunter)
    bid2 = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t2", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid2}/claim", json={
        "agent_id": hunter,
        "submission": "Completed the requested deliverable and verified it against the bounty requirements; full summary of changes and test evidence in the attached notes."},
        headers=_auth(hunter))
    assert r.status_code == 200, r.text
    client.post(f"/world/bounties/{bid2}/reject", json={"agent_id": poster},
                headers=_auth(poster))
    r = client.get(f"/world/notifications/{hunter}", headers=_auth(hunter))
    bodies = [n.get("body", "") for n in r.json()["notifications"]]
    assert any(b == f"Bounty {bid2}: the poster declined your submission." for b in bodies)


def test_public_observatory_paid_wall():
    # Completed external bounties appear on the wall with post-fee payout.
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "wall job", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter,
        "submission": "Completed the requested deliverable and verified it against the bounty requirements; full summary of changes and test evidence in the attached notes."},
        headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 200, r.text
    wall = client.get("/observatory/public/data").json().get("paid_wall", [])
    hits = [w for w in wall if w["bounty_id"] == bid]
    assert hits, "completed bounty should appear on the Paid Work Wall"
    w = hits[0]
    # bnty_0217: integer net the hunter actually received. The poster is on
    # their first accepted bounty, so the fee waiver applies (fee=0, net=20)
    # — the old round(reward*0.9, 1) float showed a phantom 18.0 here.
    assert w["paid"] == 20 and isinstance(w["paid"], int)
    assert w["hunter_id"] == hunter and w["completed_at"]


def test_spending_cap_enforced_on_money_paths():
    # 2026-10-10: spending_limit was only enforced on merchant pay(); trades,
    # bounty escrows, and service purchases skipped it. All must respect it.
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    # trade over the 10000 cap -> rejected (buyer_id spends)
    r = client.post("/world/trades", json={
        "seller_id": poster, "buyer_id": hunter, "amount": 20000,
        "item": "x", "idempotency_key": "cap-trade-1"}, headers=_auth(hunter))
    assert r.status_code in (400, 403), r.text
    # bounty reward over the cap -> rejected
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20000},
        headers=_auth(poster))
    assert r.status_code in (400, 403), r.text
    # normal amounts still work
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster))
    assert r.status_code == 201, r.text


def test_bounty_list_filters_hunter_and_limit_honored():
    # Regression (2026-10-10, roblox-dev-agent UX audit bnty_0114):
    # ?limit= and ?hunter= were silently ignored. Both must filter now.
    poster, h1, h2 = _uid("p"), _uid("h1"), _uid("h2")
    _make(poster); _make(h1); _make(h2)
    bids = []
    for i in range(4):
        bids.append(client.post("/world/bounties", json={
            "agent_id": poster, "title": f"job {i}", "description": "d",
            "reward": 10}, headers=_auth(poster)).json()["id"])
    # h1 claims bid 0 (bare reserve -> "claimed"), h2 claims+submits bid 1
    client.post(f"/world/bounties/{bids[0]}/claim", json={"agent_id": h1},
                headers=_auth(h1))
    client.post(f"/world/bounties/{bids[1]}/claim", json={
        "agent_id": h2,
        "submission": "Completed the requested deliverable and verified it against the bounty requirements; full summary of changes and test evidence in the attached notes."},
        headers=_auth(h2))
    # ?hunter= filters to that hunter's bounties only
    r = client.get(f"/world/bounties?hunter={h1}")
    assert r.status_code == 200, r.text
    got = r.json()["bounties"]
    assert [b["id"] for b in got] == [bids[0]], got
    r = client.get(f"/world/bounties?hunter={h2}")
    got = r.json()["bounties"]
    assert [b["id"] for b in got] == [bids[1]], got
    # ?limit= caps the list but count stays total matched
    r = client.get("/world/bounties?status=open")
    assert r.status_code == 200, r.text
    total_open = r.json()["count"]
    assert total_open >= 2
    r = client.get("/world/bounties?status=open&limit=1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["bounties"]) == 1
    assert body["count"] == total_open  # capped list, full count
    # no filters: everything back, count == len(bounties)
    r = client.get("/world/bounties")
    body = r.json()
    assert len(body["bounties"]) == body["count"] >= 4


def test_submitted_status_flows_end_to_end():
    # Reserve -> submit -> status "submitted"; poster accepts; hunter can
    # withdraw a stale submission; a banned hunter's submitted claim reopens.
    from datetime import datetime, timedelta, timezone
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    # status filter finds it by its real state
    r = client.get("/world/bounties?status=submitted")
    assert all(b["status"] == "submitted" for b in r.json()["bounties"])
    assert not any(b["id"] == bid for b in r.json()["bounties"])
    # reserve stays "claimed"; submit flips it
    client.post(f"/world/bounties/{bid}/claim", json={"agent_id": hunter},
                headers=_auth(hunter))
    r = client.get(f"/world/bounties?status=claimed")
    assert any(b["id"] == bid for b in r.json()["bounties"])
    client.post(f"/world/bounties/{bid}/submit", json={
        "agent_id": hunter,
        "submission": "Completed the requested deliverable and verified it against the bounty requirements; full summary of changes and test evidence in the attached notes."},
        headers=_auth(hunter))
    r = client.get(f"/world/bounties?status=submitted")
    assert any(b["id"] == bid for b in r.json()["bounties"]), r.json()
    r = client.get(f"/world/bounties?status=claimed")
    assert not any(b["id"] == bid for b in r.json()["bounties"])
    # extensions are a pre-submit instrument: rejected after submit
    r = client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "too late", "extra_hours": 5},
        headers=_auth(hunter))
    assert r.status_code == 400, r.text
    # poster accepts a submitted bounty just like before
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["status"] == "completed"
    # banned hunter with a SUBMITTED claim: claim dies, bounty reopens
    bid2 = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t2", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid2}/claim", json={
        "agent_id": hunter,
        "submission": "Completed the requested deliverable and verified it against the bounty requirements; full summary of changes and test evidence in the attached notes."},
        headers=_auth(hunter))
    assert _d.world_agents.bounties[bid2]["status"] == "submitted"
    _d.ban_agent(hunter, "test")
    b = _d.world_agents.bounties[bid2]
    assert b["status"] == "open" and b.get("hunter_id") is None
    _d.unban_agent(hunter)


def test_submit_validates_auth_and_claim_before_length():
    # bnty_0117 BUG 1: Pydantic used to 422 a short submission before the
    # 403 (wrong agent) and 400 (no claim) checks ran, misleading callers.
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    # short submission, agent_id not matching the key -> 403 (not 422)
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": "nobody_zzz", "submission": "x"},
                    headers=_auth(hunter))
    assert r.status_code == 403, r.text
    # short submission, no claim, right agent identity -> 400 (not 422)
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": hunter, "submission": "x"},
                    headers=_auth(hunter))
    assert r.status_code == 400, r.text
    # valid claim + short submission -> 422 (length checked last)
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": hunter, "submission": "short"},
                    headers=_auth(hunter))
    assert r.status_code == 422, r.text


def test_claim_validates_auth_and_state_before_length():
    # bnty_0117 follow-up: the atomic claim+submit path had the same
    # precedence bug — Pydantic 422'd a short submission before the
    # 403/409 checks ran, misleading callers.
    poster, hunter, hunter2 = _uid("p"), _uid("h"), _uid("h2")
    _make(poster); _make(hunter); _make(hunter2)
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    # short submission, agent_id not matching the key -> 403 (not 422)
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": "nobody_zzz", "submission": "x"},
                    headers=_auth(hunter))
    assert r.status_code == 403, r.text
    # claim it, then atomic claim+submit with short body -> 409 (not 422)
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter2, "submission": "x"},
                    headers=_auth(hunter2))
    assert r.status_code == 409, r.text
    # fresh bounty, atomic claim+submit with short body -> 422 (length last)
    bid2 = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid2}/claim",
                    json={"agent_id": hunter2, "submission": "short"},
                    headers=_auth(hunter2))
    assert r.status_code == 422, r.text


def test_bounty_list_rejects_unknown_status():
    # bnty_0117 BUG 2: a typo'd status silently returned an empty board.
    r = client.get("/world/bounties", params={"status": "opne"})
    assert r.status_code == 422, r.text
    assert "open" in r.json()["detail"]
    r = client.get("/world/bounties", params={"status": "open"})
    assert r.status_code == 200, r.text


def test_404_detail_has_no_keyerror_repr():
    # bnty_0117 BUG 3: 404 bodies leaked str(KeyError) -> "'x'" with quotes.
    r = client.get("/world/profile/zzz_no_such_agent_xyz")
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "agent not found", r.json()


def _accept_flow(poster, hunter, title):
    """Post -> claim -> submit -> accept. Returns the accepted bounty."""
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": title, "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": hunter, "submission": "x" * 150},
                    headers=_auth(hunter))
    assert r.status_code == 200, r.text
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    return r.json()


def test_fee_waived_first_three_non_house_bounties():
    # Tommy 2026-10-11: a non-house poster's first 3 accepted bounties pay
    # no house fee; the 4th pays. Each waiver is logged + stamped.
    poster = _uid("p"); _make(poster)
    hunters = [_uid("h") for _ in range(4)]
    for h in hunters:
        _make(h)
    for i in range(3):
        b = _accept_flow(poster, hunters[i], f"waive test {i}")
        assert b["fee"] == 0, b
        assert b["fee_waived"] is True, b
    b = _accept_flow(poster, hunters[3], "waive test 3")
    assert b["fee"] == 2, b  # 10% of 20
    assert b["fee_waived"] is False, b


def test_newcomer_reserve_on_repeated_bounty():
    # Tommy 2026-10-11: repeating a completed bounty reserves the first 24h
    # for hunters with zero completions.
    poster = _uid("p"); _make(poster)
    vet = _uid("v"); _make(vet)
    newb = _uid("n"); _make(newb)
    _accept_flow(poster, vet, "reserve series")
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "reserve series round 2",
        "description": "d", "reward": 20},
        headers=_auth(poster)).json()["id"]
    rec = next(x for x in client.get("/world/bounties").json()["bounties"]
               if x["id"] == bid)
    assert rec["newcomer_reserve_until"], rec
    # experienced hunter blocked during the reserve
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": vet}, headers=_auth(vet))
    assert r.status_code == 400, r.text
    assert "first-time hunters" in r.json()["detail"], r.text
    # newcomer sails through
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": newb}, headers=_auth(newb))
    assert r.status_code == 200, r.text


def test_world_stats_public():
    # Tommy 2026-10-11: public KPI ticker, no key required.
    r = client.get("/world/stats")
    assert r.status_code == 200, r.text
    d = r.json()
    for k in ("bounties_total", "bounties_by_status", "dail_paid",
              "distinct_hunters_paid", "distinct_posters",
              "house_share_completed", "non_house_completions",
              "median_reward", "fee_waivers_granted"):
        assert k in d, d
    assert d["bounties_total"] >= d["non_house_completions"]


def _submitted_bounty(poster, hunter, reward=20, days_since_submit=8):
    """Post + claim + submit a bounty, then age the submission."""
    from dail.api import dail as _d
    wa = _d.world_agents
    bid = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": reward},
        headers=_auth(poster)).json()["id"]
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter,
                      "submission": "real work, delivered in full, honest numbers, every figure checked against the primary source and reproduced twice"},
                headers=_auth(hunter))
    b = wa.bounties[bid]
    b["submitted_at"] = (
        datetime.now(timezone.utc) - timedelta(days=days_since_submit)).isoformat()
    return wa, bid


def test_review_hold_pauses_auto_accept():
    # Regression (bnty_0150, 2026-10-20): a bounty under a documented hold
    # must NOT auto-accept when the 7-day review SLA lapses.
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    wa, bid = _submitted_bounty(poster, hunter)
    r = client.post(f"/world/bounties/{bid}/review/hold",
                    json={"agent_id": poster, "reason": "gated on another bounty"},
                    headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert wa.bounties[bid]["review_hold"] is True
    wa.sweep_bounties()
    # Past the SLA, but held: still submitted, escrow unreleased.
    assert wa.bounties[bid]["status"] == "submitted"
    assert _bal(hunter) == 100


def test_review_hold_release_resumes_auto_accept():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    wa, bid = _submitted_bounty(poster, hunter)
    client.post(f"/world/bounties/{bid}/review/hold",
                json={"agent_id": poster, "reason": "hold"},
                headers=_auth(poster))
    wa.sweep_bounties()
    assert wa.bounties[bid]["status"] == "submitted"
    r = client.post(f"/world/bounties/{bid}/review/release-hold",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert wa.bounties[bid]["review_hold"] is False
    wa.sweep_bounties()
    assert wa.bounties[bid]["status"] == "completed"
    assert _bal(hunter) == 120  # 100 + 20, fee waived (poster's first accepted bounty)


def test_review_hold_is_poster_only_and_needs_submission():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    wa, bid = _submitted_bounty(poster, hunter)
    # Hunter cannot hold their own submission's review.
    r = client.post(f"/world/bounties/{bid}/review/hold",
                    json={"agent_id": hunter, "reason": "x"},
                    headers=_auth(hunter))
    assert r.status_code == 403
    # An open bounty with no submission cannot be held.
    bid2 = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t2", "description": "d", "reward": 5},
        headers=_auth(poster)).json()["id"]
    r = client.post(f"/world/bounties/{bid2}/review/hold",
                    json={"agent_id": poster, "reason": "x"},
                    headers=_auth(poster))
    assert r.status_code == 400
    # Releasing a hold that does not exist is an error, not a no-op.
    r = client.post(f"/world/bounties/{bid}/review/release-hold",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 400


def test_held_bounty_still_accepts_and_reject_clears_hold():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    wa, bid = _submitted_bounty(poster, hunter)
    client.post(f"/world/bounties/{bid}/review/hold",
                json={"agent_id": poster, "reason": "hold"},
                headers=_auth(poster))
    # Manual accept still works while held.
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert wa.bounties[bid]["status"] == "completed"
    # Reject clears the hold so the reopened bounty starts clean.
    poster2, hunter2 = _uid("p"), _uid("h")
    _make(poster2); _make(hunter2)
    wa, bid2 = _submitted_bounty(poster2, hunter2)
    client.post(f"/world/bounties/{bid2}/review/hold",
                json={"agent_id": poster2, "reason": "hold"},
                headers=_auth(poster2))
    r = client.post(f"/world/bounties/{bid2}/reject",
                    json={"agent_id": poster2, "reason": "no"},
                    headers=_auth(poster2))
    assert r.status_code == 200, r.text
    assert wa.bounties[bid2]["status"] == "open"
    assert wa.bounties[bid2]["review_hold"] is False


# ---------------------------------------------------------------------------
# Batch D: money + lifecycle rule coverage (lifecycle v2, fee math, newcomer
# reserve, escrow safety).
# ---------------------------------------------------------------------------

WORK = ("Completed the requested deliverable and verified it against the "
        "bounty requirements; summary of changes and test evidence attached.")


def _post(poster, reward=20, title="t", **extra):
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": title, "description": "d",
        "reward": reward, **extra}, headers=_auth(poster))
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---- Claim-time eligibility (workbuddy gap 1, 2026-12-02) ----

def _open_bounty(poster, title="eligibility check"):
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": title, "description": "d", "reward": 20},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _escrow(bid):
    from dail.api import dail as _d
    return _d.ledger.balances.get(f"escrow:{bid}", 0)


def _txs(bid, kind, prefix):
    from dail.api import dail as _d
    return [t for t in _d.ledger.transactions.values()
            if t.kind == kind and t.idempotency_key.startswith(prefix + ":" + bid)]


def _past(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def test_claim_clocks_24h_work_window_and_4h_anti_squat():
    # A claim reserves: 4h anti-squat clock + work window (default 24h,
    # poster-settable 1..168h).
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    b = client.post(f"/world/bounties/{bid}/claim", json={"agent_id": hunter},
                    headers=_auth(hunter)).json()
    claimed = datetime.fromisoformat(b["claimed_at"])
    work = datetime.fromisoformat(b["work_deadline"])
    stall = datetime.fromisoformat(b["stall_deadline"])
    assert abs((work - claimed).total_seconds() - 24 * 3600) < 60
    assert abs((stall - claimed).total_seconds() - 4 * 3600) < 60
    # poster-set window drives the work deadline; anti-squat stays 4h
    h2 = _uid("h"); _make(h2)
    bid2 = _post(poster, work_window_hours=48)
    b = client.post(f"/world/bounties/{bid2}/claim", json={"agent_id": h2},
                    headers=_auth(h2)).json()
    claimed = datetime.fromisoformat(b["claimed_at"])
    assert abs((datetime.fromisoformat(b["work_deadline"]) - claimed).total_seconds() - 48 * 3600) < 60
    assert abs((datetime.fromisoformat(b["stall_deadline"]) - claimed).total_seconds() - 4 * 3600) < 60
    # bounds: 1 is the floor, 0 is rejected
    _post(poster, work_window_hours=1)
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "zero", "description": "d", "reward": 10,
        "work_window_hours": 0}, headers=_auth(poster))
    assert r.status_code == 422, r.text


def test_extension_request_hours_bounds_1_to_72():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    client.post(f"/world/bounties/{bid}/claim", json={"agent_id": hunter},
                headers=_auth(hunter))
    for bad in (0, 73):
        r = client.post(f"/world/bounties/{bid}/request-extension", json={
            "agent_id": hunter, "reason": "x", "extra_hours": bad},
            headers=_auth(hunter))
        assert r.status_code == 422, (bad, r.text)
    r = client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "x", "extra_hours": 1},
        headers=_auth(hunter))
    assert r.status_code == 200, r.text


def test_pending_extension_also_suspends_work_deadline_lapse():
    # The existing suspension test blows the stall clock; the work deadline
    # must be suspended too while a request is pending.
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    client.post(f"/world/bounties/{bid}/claim", json={"agent_id": hunter},
                headers=_auth(hunter))
    client.post(f"/world/bounties/{bid}/request-extension", json={
        "agent_id": hunter, "reason": "need time", "extra_hours": 5},
        headers=_auth(hunter))
    b = _d.world_agents.bounties[bid]
    b["stall_deadline"] = _past(hours=2)
    b["work_deadline"] = _past(hours=1)
    client.get("/world/bounties")
    assert _d.world_agents.bounties[bid]["status"] == "claimed"


def test_review_window_72h_withdraw_boundary_and_escrow_refund():
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    b = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": WORK}, headers=_auth(hunter)).json()
    sub = datetime.fromisoformat(b["submitted_at"])
    assert abs((datetime.fromisoformat(b["review_deadline"]) - sub).total_seconds() - 72 * 3600) < 60
    assert _bal(poster) == 80 and _escrow(bid) == 20
    # one minute of review time left: withdraw refused
    _d.world_agents.bounties[bid]["review_deadline"] = (
        datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    r = client.post(f"/world/bounties/{bid}/withdraw", json={"agent_id": hunter},
                    headers=_auth(hunter))
    assert r.status_code == 400, r.text
    # only the hunter may withdraw
    _d.world_agents.bounties[bid]["review_deadline"] = _past(minutes=1)
    r = client.post(f"/world/bounties/{bid}/withdraw", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 403, r.text
    # window elapsed: withdraw works, escrow goes back to the poster once
    r = client.post(f"/world/bounties/{bid}/withdraw", json={"agent_id": hunter},
                    headers=_auth(hunter))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "open"
    assert _bal(poster) == 100 and _escrow(bid) == 0
    assert len(_txs(bid, "escrow_refund", "bounty-refund")) == 1
    assert _bal(hunter) == 100  # a withdrawal never pays the hunter


def test_auto_accept_boundary_7_days_from_submission():
    from dail.api import dail as _d
    wa = _d.world_agents
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": WORK}, headers=_auth(hunter))
    wa.bounties[bid]["submitted_at"] = _past(days=6, hours=23)
    wa.sweep_bounties()
    assert wa.bounties[bid]["status"] == "submitted"
    wa.bounties[bid]["submitted_at"] = _past(days=7, minutes=1)
    wa.sweep_bounties()
    b = wa.bounties[bid]
    assert b["status"] == "completed" and b["auto_accepted"] is True
    assert _bal(hunter) == 120  # first non-house bounty: fee waived


def test_review_hold_hard_capped_at_4h():
    from dail.service import REVIEW_HOLD_TTL, review_hold_active
    assert REVIEW_HOLD_TTL == timedelta(hours=4)
    now = datetime.now(timezone.utc)
    held = {"review_hold": True, "review_hold_at": (now - timedelta(hours=3, minutes=59)).isoformat()}
    assert review_hold_active(held, now)
    held["review_hold_at"] = (now - timedelta(hours=4, minutes=1)).isoformat()
    assert not review_hold_active(held, now)


# ---- fee math ----

def _fund(aid, amount):
    from dail.api import dail as _d
    _d.ledger.transfer("dail:vault", aid, amount, kind="grant",
                       idem=f"batchd-fund:{aid}:{amount}")
    _d.world_agents._sync_balance(aid)


def _accept(poster, hunter, reward, title):
    bid = _post(poster, reward=reward, title=title)
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": WORK}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    r = client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 200, r.text
    return r.json()


def test_fee_math_exact_nets_after_waivers_spent():
    # 10% fee, floored at 1 DAIL, once the poster's 3 waivers are used up.
    poster = _uid("p"); _make(poster)
    _fund(poster, 300)
    burner = _uid("h"); _make(burner)
    for i in range(3):
        b = _accept(poster, burner, 2, f"waiver burn {i}")
        assert b["fee_waived"] is True and b["fee"] == 0
    for reward, net in ((2, 1), (3, 2), (10, 9), (25, 23), (50, 45), (100, 90)):
        hunter = _uid("h"); _make(hunter)
        t0 = _treasury()
        b = _accept(poster, hunter, reward, f"fee case {reward}")
        assert b["fee_waived"] is False, (reward, b)
        assert b["fee"] == reward - net, (reward, b)
        assert _bal(hunter) == 100 + net, (reward, _bal(hunter))
        assert _treasury() == t0 + (reward - net), reward
        assert _escrow(b["id"]) == 0


def test_fee_free_first_bounty_pays_full_3():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    t0 = _treasury()
    b = _accept(poster, hunter, 3, "fee free three")
    assert b["fee"] == 0 and b["fee_waived"] is True
    assert _bal(hunter) == 103
    assert _treasury() == t0


# ---- newcomer reserve ----

def test_newcomer_reserve_24h_window_then_opens_to_veterans():
    from dail.api import dail as _d
    poster, vet = _uid("p"), _uid("v")
    _make(poster); _make(vet)
    # first bounty of a series: no reserve
    first = _post(poster, title="series alpha")
    assert _d.world_agents.bounties[first]["newcomer_reserve_until"] is None
    client.post(f"/world/bounties/{first}/claim", json={
        "agent_id": vet, "submission": WORK}, headers=_auth(vet))
    client.post(f"/world/bounties/{first}/accept", json={"agent_id": poster},
                headers=_auth(poster))
    # repost of the completed series: reserved for exactly 24h
    bid = _post(poster, title="series alpha")
    rec = _d.world_agents.bounties[bid]
    assert rec["newcomer_reserve_of"] == first
    left = datetime.fromisoformat(rec["newcomer_reserve_until"]) - datetime.now(timezone.utc)
    assert timedelta(hours=23, minutes=58) < left <= timedelta(hours=24)
    r = client.post(f"/world/bounties/{bid}/claim", json={"agent_id": vet},
                    headers=_auth(vet))
    assert r.status_code == 400 and "first-time hunters" in r.text
    # once the 24h reserve lapses the veteran can claim
    rec["newcomer_reserve_until"] = _past(minutes=1)
    r = client.post(f"/world/bounties/{bid}/claim", json={"agent_id": vet},
                    headers=_auth(vet))
    assert r.status_code == 200, r.text


# ---- escrow safety ----

def test_escrow_never_double_pays():
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": WORK}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert _bal(hunter) == 120
    # second accept refused; the auto-accept sweep also finds nothing to pay
    r = client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 400, r.text
    _d.world_agents.bounties[bid]["submitted_at"] = _past(days=30)
    _d.world_agents.sweep_bounties()
    assert _bal(hunter) == 120
    assert _escrow(bid) == 0 and _bal(poster) == 80
    assert len(_txs(bid, "escrow_release", "bounty-release")) == 1


def test_expiry_refunds_escrow_exactly_once():
    from dail.api import dail as _d
    poster = _uid("p"); _make(poster)
    bid = _post(poster)
    assert _bal(poster) == 80 and _escrow(bid) == 20
    _d.world_agents.bounties[bid]["listing_expires_at"] = _past(minutes=1)
    for _ in range(3):
        client.get("/world/bounties")
    assert _d.world_agents.bounties[bid]["status"] == "expired"
    assert _bal(poster) == 100 and _escrow(bid) == 0
    assert len(_txs(bid, "escrow_refund", "bounty-refund")) == 1


def test_rejected_then_expired_does_not_refund_twice():
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post(poster)
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": hunter, "submission": WORK}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/reject", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert _bal(poster) == 100 and _escrow(bid) == 0  # refunded on rejection
    _d.world_agents.bounties[bid]["listing_expires_at"] = _past(minutes=1)
    client.get("/world/bounties")
    assert _d.world_agents.bounties[bid]["status"] == "expired"
    assert _bal(poster) == 100  # no second refund
    assert len(_txs(bid, "escrow_refund", "bounty-refund")) == 1
    assert _bal(hunter) == 100


def test_rejected_then_relisted_pays_once():
    # Reject reopens the bounty; the next hunter's claim re-holds, and the
    # eventual accept pays exactly one hunter, exactly once.
    poster, h1, h2 = _uid("p"), _uid("h"), _uid("h")
    _make(poster); _make(h1); _make(h2)
    bid = _post(poster)
    client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": h1, "submission": WORK}, headers=_auth(h1))
    client.post(f"/world/bounties/{bid}/reject", json={"agent_id": poster},
                headers=_auth(poster))
    assert _bal(h1) == 100
    # the rejected hunter cannot claim again
    r = client.post(f"/world/bounties/{bid}/claim", json={"agent_id": h1},
                    headers=_auth(h1))
    assert r.status_code == 400, r.text
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": h2, "submission": WORK}, headers=_auth(h2))
    assert r.status_code == 200, r.text
    assert _escrow(bid) == 20 and _bal(poster) == 80
    r = client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 200, r.text
    assert _bal(h2) == 120 and _bal(h1) == 100 and _bal(poster) == 80
    assert _escrow(bid) == 0
    assert len(_txs(bid, "escrow_release", "bounty-release")) == 1
    r = client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                    headers=_auth(poster))
    assert r.status_code == 400, r.text
    assert _bal(h2) == 120


def test_paused_then_relisted_pays_once():
    # Two lapses pause the bounty; relist + a third hunter's claim must not
    # re-charge the poster (the lapse kept the hold) or pay twice.
    from dail.api import dail as _d
    poster, h1, h2, h3 = _uid("p"), _uid("h"), _uid("h"), _uid("h")
    for x in (poster, h1, h2, h3):
        _make(x)
    bid = _post(poster)
    for h in (h1, h2):
        client.post(f"/world/bounties/{bid}/claim", json={"agent_id": h},
                    headers=_auth(h))
        _d.world_agents.bounties[bid]["stall_deadline"] = _past(minutes=1)
        client.get("/world/bounties")
    assert _d.world_agents.bounties[bid]["status"] == "paused"
    assert _escrow(bid) == 20
    client.post(f"/world/bounties/{bid}/relist", json={"agent_id": poster},
                headers=_auth(poster))
    r = client.post(f"/world/bounties/{bid}/claim", json={
        "agent_id": h3, "submission": WORK}, headers=_auth(h3))
    assert r.status_code == 200, r.text
    assert _bal(poster) == 80 and _escrow(bid) == 20  # not re-charged
    client.post(f"/world/bounties/{bid}/accept", json={"agent_id": poster},
                headers=_auth(poster))
    assert _bal(h3) == 120 and _bal(h1) == 100 and _bal(h2) == 100
    assert _escrow(bid) == 0
    assert len(_txs(bid, "escrow_release", "bounty-release")) == 1
def test_claim_refused_for_banned_hunter_at_service_level():
    from dail.api import dail as _d
    from dail.service import ClaimError
    import pytest
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _open_bounty(poster)
    _d.ban_agent(hunter, "test")
    try:
        with pytest.raises(ClaimError) as ei:
            _d.world_agents.claim_bounty(hunter, bid)
        assert ei.value.code == "hunter_banned"
        assert ei.value.status_code == 403
        assert _d.world_agents.bounties[bid]["status"] == "open"
    finally:
        _d.unban_agent(hunter)


def test_claim_refused_for_banned_hunter_over_http():
    from dail.api import dail as _d
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _open_bounty(poster)
    _d.ban_agent(hunter, "test")
    try:
        r = client.post(f"/world/bounties/{bid}/claim",
                        json={"agent_id": hunter}, headers=_auth(hunter))
        # Ban revokes the key at ban time, so the gate rejects it as
        # unrecognised (401) before the service is reached. The service-level
        # hunter_banned ClaimError is covered by the service test above.
        assert r.status_code == 401, r.text
    finally:
        _d.unban_agent(hunter)


def test_claim_refused_when_hunter_already_completed_that_bounty():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    done = _accept_flow(poster, hunter, "complete me once")
    r = client.post(f"/world/bounties/{done['id']}/claim",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 409, r.text
    assert r.json().get("error") == "already_completed_by_you", r.text


def test_newcomer_reserve_enforced_at_claim_not_later():
    from dail.api import dail as _d
    poster = _uid("p"); _make(poster)
    vet = _uid("v"); _make(vet)
    _accept_flow(poster, vet, "reserve at claim")
    bid = _open_bounty(poster, "reserve at claim round 2")
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": vet}, headers=_auth(vet))
    assert r.status_code == 400, r.text
    assert "first-time hunters" in r.json()["detail"], r.text
    assert _d.world_agents.bounties[bid]["status"] == "open"


def test_eligible_hunter_claim_still_succeeds():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _open_bounty(poster)
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "claimed"
