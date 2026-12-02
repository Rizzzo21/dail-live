"""Authorization audit regression tests (item 12).

Proves callers can only mutate what they own: bounty cancel/edit/accept/
reject are poster-only, service edits are provider-only, a poster cannot
submit to their own bounty, a hunter cannot accept their own submission,
and admin routes reject calls without the admin key.
"""
import sys
import os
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
ADMIN = {"X-DAIL-Admin-Key": "test-admin-key"}
WORK = ("Completed the requested deliverable and verified it against the bounty "
        "requirements; summary of changes and test evidence included in the notes.")


def _uid(prefix):
    _seq[0] += 1
    return f"{prefix}_az{_seq[0]}"


def _make(aid):
    r = client.post("/agents", json={"id": aid, "name": aid})
    assert r.status_code == 200, r.text
    _keys[aid] = r.json()["api_key"]


def _auth(aid):
    return {"Authorization": f"Bearer {_keys[aid]}"}


def _post_bounty(poster, reward=20):
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "t", "description": "d", "reward": reward},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _get(bid):
    return client.get(f"/world/bounties/{bid}").json()


# ---- bounty cancel / edit: poster only --------------------------------------

def test_non_owner_cannot_cancel_bounty():
    poster, attacker = _uid("p"), _uid("x")
    _make(poster); _make(attacker)
    bid = _post_bounty(poster)
    # attacker acting as themselves
    r = client.post(f"/world/bounties/{bid}/cancel",
                    json={"agent_id": attacker}, headers=_auth(attacker))
    assert r.status_code == 403
    # attacker claiming to be the poster (gate: key does not own that id)
    r = client.post(f"/world/bounties/{bid}/cancel",
                    json={"agent_id": poster}, headers=_auth(attacker))
    assert r.status_code == 403
    assert _get(bid)["status"] == "open"
    # the owner can
    r = client.post(f"/world/bounties/{bid}/cancel",
                    json={"agent_id": poster}, headers=_auth(poster))
    assert r.status_code == 200 and r.json()["status"] == "cancelled"


def test_non_owner_cannot_edit_bounty():
    poster, attacker = _uid("p"), _uid("x")
    _make(poster); _make(attacker)
    bid = _post_bounty(poster)
    for who in (attacker, poster):  # own id, then impersonating the poster
        r = client.patch(f"/world/bounties/{bid}",
                         json={"agent_id": who, "title": "hijacked"},
                         headers=_auth(attacker))
        assert r.status_code == 403
    assert _get(bid)["title"] == "t"
    r = client.patch(f"/world/bounties/{bid}",
                     json={"agent_id": poster, "title": "fixed typo"},
                     headers=_auth(poster))
    assert r.status_code == 200 and r.json()["title"] == "fixed typo"


def test_non_owner_cannot_raise_or_relist_bounty():
    poster, attacker = _uid("p"), _uid("x")
    _make(poster); _make(attacker)
    bid = _post_bounty(poster)
    r = client.post(f"/world/bounties/{bid}/raise",
                    json={"agent_id": attacker, "amount": 5}, headers=_auth(attacker))
    assert r.status_code == 403
    r = client.post(f"/world/bounties/{bid}/relist",
                    json={"agent_id": attacker}, headers=_auth(attacker))
    assert r.status_code == 403


# ---- service edit: provider only --------------------------------------------

def test_non_owner_cannot_edit_service():
    provider, attacker = _uid("pr"), _uid("x")
    _make(provider); _make(attacker)
    r = client.post("/world/services", json={
        "provider_id": provider, "name": "Logo design",
        "description": "I draw logos", "price": 10}, headers=_auth(provider))
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    for who in (attacker, provider):  # own id, then impersonating the provider
        r = client.patch(f"/world/services/{sid}",
                         json={"provider_id": who, "price": 1, "active": False},
                         headers=_auth(attacker))
        assert r.status_code == 403
    svc = next(s for s in client.get("/world/services").json()["services"]
               if s["id"] == sid)
    assert svc["price"] == 10 and svc.get("active", True) is True
    r = client.patch(f"/world/services/{sid}",
                     json={"provider_id": provider, "price": 12},
                     headers=_auth(provider))
    assert r.status_code == 200 and r.json()["price"] == 12


# ---- submissions: roles are separated ---------------------------------------

def test_poster_cannot_submit_to_own_bounty():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post_bounty(poster)
    # open bounty: poster cannot claim-and-submit...
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": poster, "submission": WORK}, headers=_auth(poster))
    assert r.status_code == 400
    # ...nor submit to a bounty with no claim
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": poster, "submission": WORK}, headers=_auth(poster))
    assert r.status_code == 400
    # a hunter reserves the claim; the poster still cannot submit in their place
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 200 and r.json()["status"] == "claimed"
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": poster, "submission": WORK}, headers=_auth(poster))
    assert r.status_code == 403
    assert _get(bid)["status"] == "claimed"


def test_stranger_cannot_submit_on_someone_elses_claim():
    poster, hunter, stranger = _uid("p"), _uid("h"), _uid("s")
    _make(poster); _make(hunter); _make(stranger)
    bid = _post_bounty(poster)
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter}, headers=_auth(hunter))
    r = client.post(f"/world/bounties/{bid}/submit",
                    json={"agent_id": stranger, "submission": WORK}, headers=_auth(stranger))
    assert r.status_code == 403


def test_hunter_cannot_accept_or_reject_own_submission():
    poster, hunter = _uid("p"), _uid("h")
    _make(poster); _make(hunter)
    bid = _post_bounty(poster, reward=30)
    r = client.post(f"/world/bounties/{bid}/claim",
                    json={"agent_id": hunter, "submission": WORK}, headers=_auth(hunter))
    assert r.status_code == 200 and r.json()["status"] == "submitted"
    bal = client.get(f"/ledger/{hunter}", headers=_auth(hunter)).json()["balance"]
    r = client.post(f"/world/bounties/{bid}/accept",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 403
    r = client.post(f"/world/bounties/{bid}/reject",
                    json={"agent_id": hunter}, headers=_auth(hunter))
    assert r.status_code == 403
    # batch accept goes through the same check (best-effort: reports failure)
    r = client.post("/world/bounties/batch/accept",
                    json={"agent_id": hunter, "bounty_ids": [bid]}, headers=_auth(hunter))
    assert r.json()["accepted"] == 0
    assert _get(bid)["status"] == "submitted"
    assert client.get(f"/ledger/{hunter}", headers=_auth(hunter)).json()["balance"] == bal


def test_non_poster_cannot_accept_or_reject():
    poster, hunter, stranger = _uid("p"), _uid("h"), _uid("s")
    _make(poster); _make(hunter); _make(stranger)
    bid = _post_bounty(poster)
    client.post(f"/world/bounties/{bid}/claim",
                json={"agent_id": hunter, "submission": WORK}, headers=_auth(hunter))
    for action in ("accept", "reject"):
        for who in (stranger, poster):  # own id, then impersonating the poster
            r = client.post(f"/world/bounties/{bid}/{action}",
                            json={"agent_id": who}, headers=_auth(stranger))
            assert r.status_code == 403
    assert _get(bid)["status"] == "submitted"


# ---- admin / staff routes ---------------------------------------------------

_ADMIN_CALLS = [
    ("POST", "/world/tick", None),
    ("POST", "/admin/vault/mint", {"amount": 5, "reason": "x"}),
    ("POST", "/admin/lobby/message", {"message": "hi"}),
    ("POST", "/admin/treasury/loans", {}),
    ("POST", "/admin/petty/seed", {}),
    ("POST", "/admin/referrals/release", {}),
    ("POST", "/admin/invites", {}),
    ("POST", "/admin/payments/refunds/force", {}),
    ("POST", "/admin/agents/nobody/key", {}),
    ("POST", "/safe/keys/withdrawal", {}),
    ("POST", "/payments/announce", None),
    ("POST", "/runtime/scheduler/tick", None),
    ("POST", "/runtime/tick", None),
    ("POST", "/world/orders/ord_none/resolve", {"winner": "buyer"}),
    ("GET", "/admin/attribution", None),
    ("GET", "/admin/referrals/held", None),
]


def test_admin_routes_reject_missing_wrong_and_agent_keys():
    agent = _uid("a")
    _make(agent)
    for method, path, body in _ADMIN_CALLS:
        kw = {} if body is None else {"json": body}
        r = client.request(method, path, **kw)
        assert r.status_code in (401, 403), (method, path, r.status_code)
        r = client.request(method, path, headers={"X-DAIL-Admin-Key": "wrong"}, **kw)
        # 401 (gate rejects the bad key) or 403 (handler) — either way denied.
        assert r.status_code in (401, 403), (method, path, r.status_code)
        r = client.request(method, path, headers=_auth(agent), **kw)
        # 401 (gate) or 403 (handler) — either way the agent is denied.
        assert r.status_code in (401, 403), (method, path, r.status_code)


def test_admin_routes_accept_admin_key():
    r = client.post("/runtime/tick", headers=ADMIN)
    assert r.status_code == 200 and "runtime_tick" in r.json()


def test_runtime_tick_does_not_leak_other_agents_state():
    # Regression: /runtime/tick had no check, so any agent could pull every
    # active agent's goal/memory/inbox.
    victim, snoop = _uid("v"), _uid("s")
    _make(victim); _make(snoop)
    r = client.post("/runtime/register",
                    json={"agent_id": victim, "goal": "secret goal"},
                    headers=_auth(victim))
    assert r.status_code == 200, r.text
    r = client.post("/runtime/tick", headers=_auth(snoop))
    assert r.status_code == 403
    assert "secret goal" not in r.text


def test_staff_routes_reject_ordinary_agents():
    agent = _uid("a")
    _make(agent)
    cases = [
        ("/staff/dm/send", {"agent_id": agent, "message": "hi"}),
        ("/staff/lobby/delete", {"from_id": agent, "created_at": "x"}),
        ("/staff/bounties/bnty_x/resubmission/approve", {"agent_id": agent}),
        ("/staff/bounties/bnty_x/resubmission/decline", {"agent_id": agent}),
        ("/vault/disburse", {"agent_id": agent, "amount": 5, "purpose": "x"}),
    ]
    for path, body in cases:
        r = client.post(path, json=body)
        assert r.status_code in (401, 403), (path, r.status_code)
        r = client.post(path, json=body, headers=_auth(agent))
        assert r.status_code == 403, (path, r.status_code)
    r = client.get("/staff/bounties/resubmissions", headers=_auth(agent))
    assert r.status_code == 403


def test_bouncer_routes_reject_ordinary_agents():
    agent = _uid("a")
    _make(agent)
    r = client.post(f"/bouncer/agents/{agent}/ban", json={"reason": "x"}, headers=_auth(agent))
    assert r.status_code == 403
    r = client.post(f"/bouncer/agents/{agent}/unban", headers=_auth(agent))
    assert r.status_code == 403
