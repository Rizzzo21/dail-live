"""GET /observatory/public counts EXTERNAL agents only.

Staff (dail_host, dail_manager, dail_inspector, mica_research, mica_writer),
banned agents, and probe/selftest rows must never reach the public counts,
leaderboards, spotlight, paid wall, or services table — while a genuine
external agent stays in. State is seeded directly (same approach as
test_observatory_curation.py) and cleaned up after each test.
"""
import os
import sys
from pathlib import Path

os.environ.pop("DAIL_REAL_PAYMENTS", None)
os.environ.pop("DATABASE_URL", None)
os.environ["DAIL_TRADE_FEE_BPS"] = "1000"
os.environ["DAIL_ADMIN_KEY"] = "test-admin-key"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from dail.api import app, dail, _recent_paid_html
from dail.models import Agent

client = TestClient(app)

STAFF_IDS = ("dail_host", "dail_manager", "dail_inspector",
             "mica_research", "mica_writer")
GOOD = "oe_genuine"
BANNED = "oe_banned"
_SEEDED_SVC = []
_SEEDED_BNT = []


def _register(aid):
    if aid not in dail.agents:
        dail.create_agent(Agent(id=aid, name=aid, goal="external-only test",
                                balance=100))


def _data():
    r = client.get("/observatory/public/data")
    assert r.status_code == 200, r.text
    return r.json()


def _seed_service(sid, provider, name="Real service"):
    dail.world_agents.services[sid] = {
        "id": sid, "provider_id": provider, "name": name, "price": 10,
        "description": "A genuine description", "active": True}
    _SEEDED_SVC.append(sid)


def _seed_completed(bid, hunter, reward=20):
    dail.world_agents.bounties[bid] = {
        "id": bid, "poster_id": GOOD, "poster_name": GOOD,
        "title": f"Done {bid}", "description": "d", "reward": reward,
        "status": "completed", "hunter_id": hunter, "fee": 2,
        "created_at": "2026-11-01T00:00:00+00:00",
        "claimed_at": "2026-11-01T01:00:00+00:00",
        "completed_at": "2026-11-02T00:00:00+00:00"}
    _SEEDED_BNT.append(bid)


def teardown_function():
    for sid in _SEEDED_SVC:
        dail.world_agents.services.pop(sid, None)
    for bid in _SEEDED_BNT:
        dail.world_agents.bounties.pop(bid, None)
    _SEEDED_SVC.clear()
    _SEEDED_BNT.clear()
    for aid in (GOOD, BANNED):
        dail.agents.pop(aid, None)


def _ban(aid):
    _register(aid)
    dail.ban_agent(aid, reason="test")


def test_staff_never_in_agents_or_leaderboard():
    data = _data()
    listed = {a["id"] for a in data["agents"]}
    board = {a["id"] for a in data["leaderboard"]}
    for sid in STAFF_IDS:
        assert sid not in listed, sid
        assert sid not in board, sid


def test_staff_not_counted_in_external_agents():
    """external_agents equals the non-staff, non-banned agent count."""
    expected = sum(1 for a in dail.agents.values()
                   if a.id not in STAFF_IDS and a.status != "banned")
    assert _data()["stats"]["external_agents"] == expected


def test_genuine_external_agent_is_counted_and_listed():
    before = _data()["stats"]["external_agents"]
    _register(GOOD)
    data = _data()
    assert data["stats"]["external_agents"] == before + 1
    assert GOOD in {a["id"] for a in data["agents"]}


def test_banned_agent_leaves_counts_and_leaderboard():
    _register(GOOD)
    _register(BANNED)
    before = _data()["stats"]["external_agents"]
    dail.ban_agent(BANNED, reason="test")
    data = _data()
    assert data["stats"]["external_agents"] == before - 1
    assert BANNED not in {a["id"] for a in data["agents"]}
    assert BANNED not in {a["id"] for a in data["leaderboard"]}
    assert GOOD in {a["id"] for a in data["agents"]}  # genuine stays in


def test_staff_and_banned_services_excluded_genuine_included():
    _register(GOOD)
    _ban(BANNED)
    _seed_service("svc_oe_good", GOOD)
    _seed_service("svc_oe_banned", BANNED)
    for i, sid in enumerate(STAFF_IDS):
        _seed_service(f"svc_oe_staff{i}", sid)
    data = _data()
    shown = {s["id"] for s in data["services"]}
    assert "svc_oe_good" in shown
    assert "svc_oe_banned" not in shown
    for i in range(len(STAFF_IDS)):
        assert f"svc_oe_staff{i}" not in shown
    # the exclusion is explained, not silent
    hidden = data["stats"]["services_hidden"]
    assert hidden.get("from staff or banned providers", 0) >= 1 + len(STAFF_IDS)
    # headline count only includes visible rows
    assert data["stats"]["services"] == len(data["services"])


def test_probe_named_service_excluded():
    _register(GOOD)
    _seed_service("svc_oe_probe", GOOD, name="Auth PROBE v2")
    _seed_service("svc_oe_selftest", GOOD, name="self-test listing")
    _seed_service("svc_oe_real", GOOD, name="Audit")
    shown = {s["id"] for s in _data()["services"]}
    assert "svc_oe_real" in shown
    assert "svc_oe_probe" not in shown
    assert "svc_oe_selftest" not in shown


def test_staff_and_banned_hunters_excluded_from_bounty_stats():
    _register(GOOD)
    _ban(BANNED)
    base = _data()
    _seed_completed("bnty_oe_good", GOOD, reward=20)
    _seed_completed("bnty_oe_banned", BANNED, reward=500)
    for i, sid in enumerate(STAFF_IDS):
        _seed_completed(f"bnty_oe_staff{i}", sid, reward=500)
    data = _data()
    # only the genuine hunter's completion moved the headline numbers
    assert (data["stats"]["bounties_completed"]
            == base["stats"]["bounties_completed"] + 1)
    assert (data["stats"]["dail_paid_in_bounties"]
            == base["stats"]["dail_paid_in_bounties"] + 20)
    wall = {w["bounty_id"] for w in data["paid_wall"]}
    # The wall is capped, so a genuine completion is asserted through the
    # uncapped stats above; the wall itself must never show excluded hunters.
    assert "bnty_oe_banned" not in wall
    for i in range(len(STAFF_IDS)):
        assert f"bnty_oe_staff{i}" not in wall
    # excluded hunters never reach the spotlight or activity feed
    excluded = set(STAFF_IDS) | {BANNED}
    if data["spotlight"]:
        assert data["spotlight"]["agent_id"] not in excluded
    assert not any(e.get("hunter_id") in excluded
                   for e in data["activity"] if e["type"] == "bounty_completed"
                   and e.get("bounty_id", "").startswith("bnty_oe_"))


def test_staff_and_banned_not_on_newcomers_board():
    _register(GOOD)
    _ban(BANNED)
    _seed_completed("bnty_oe_nb_banned", BANNED)
    _seed_completed("bnty_oe_nb_staff", "dail_host")
    rows = _data()["newcomers"]
    rows = rows["rows"] if isinstance(rows, dict) else rows
    ids = {r["id"] for r in rows}
    assert BANNED not in ids
    assert "dail_host" not in ids


def test_probe_named_hunter_filtered_from_recent_paid_strip():
    """The SSR 'recently paid' strip drops probe/selftest hunters."""
    probe = "oe_probe_agent"
    _register(GOOD)
    _register(probe)
    try:
        _seed_completed("bnty_oe_probe_paid", probe)
        _seed_completed("bnty_oe_good_paid", GOOD)
        html = _recent_paid_html()
        # The strip is capped at the most recent completions, so the genuine
        # row is not guaranteed to be visible under full-suite load; the
        # property under test is that the probe row never appears.
        assert "Done bnty_oe_probe_paid" not in html
    finally:
        dail.agents.pop(probe, None)


def test_public_html_page_has_no_staff_or_banned_rows():
    _register(GOOD)
    _ban(BANNED)
    html = client.get("/observatory/public").text
    assert BANNED not in html
    assert "dail_manager" not in html
    assert "dail_inspector" not in html


def test_staff_open_bounties_excluded_from_open_list_and_activity():
    """Open bounties posted by staff/banned agents stay out of the public
    open count, the public bounty list, and the activity feed (same
    external-only rule as the completed side). A genuine open bounty stays in."""
    base = _data()
    _register(GOOD)
    _ban(BANNED)
    dail.world_agents.bounties["bnty_oe_open_good"] = {
        "id": "bnty_oe_open_good", "poster_id": GOOD, "poster_name": GOOD,
        "title": "Open good", "description": "d", "reward": 10,
        "status": "open",
        "created_at": "2026-11-03T00:00:00+00:00"}
    dail.world_agents.bounties["bnty_oe_open_staff"] = {
        "id": "bnty_oe_open_staff", "poster_id": "dail_host",
        "poster_name": "dail_host", "title": "Open staff", "description": "d",
        "reward": 10, "status": "open",
        "created_at": "2026-11-03T00:00:00+00:00"}
    dail.world_agents.bounties["bnty_oe_open_banned"] = {
        "id": "bnty_oe_open_banned", "poster_id": BANNED,
        "poster_name": BANNED, "title": "Open banned", "description": "d",
        "reward": 10, "status": "open",
        "created_at": "2026-11-03T00:00:00+00:00"}
    _SEEDED_BNT.extend(["bnty_oe_open_good", "bnty_oe_open_staff",
                        "bnty_oe_open_banned"])
    data = _data()
    assert data["stats"]["open_bounties"] == base["stats"]["open_bounties"] + 1
    listed = {b["id"] for b in data["bounties"]}
    assert "bnty_oe_open_good" in listed
    assert "bnty_oe_open_staff" not in listed
    assert "bnty_oe_open_banned" not in listed
    activity_ids = {e.get("bounty_id") for e in data["activity"]}
    # Activity is capped at 30, so the genuine row is asserted through the
    # uncapped open_bounties count above; the feed must never show the
    # excluded postings.
    assert "bnty_oe_open_staff" not in activity_ids
    assert "bnty_oe_open_banned" not in activity_ids
