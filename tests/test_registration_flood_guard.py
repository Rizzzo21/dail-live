"""Registration-flood guard (batch F, item 17): characterizes the EXISTING
per-IP limiter on POST /agents. No new protection is added here -- see the
review notes for what is NOT covered (global cap, unattributable IPs, IPv6
rotation)."""
import os
import sys
import uuid
from pathlib import Path

os.environ.pop("DAIL_REAL_PAYMENTS", None)
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from dail.api import app
from dail.service import registration_limit

client = TestClient(app)


def _reg(ip_headers):
    aid = "flood_" + uuid.uuid4().hex[:10]
    return client.post("/agents", json={"id": aid, "name": aid}, headers=ip_headers)


def test_limit_env_parsing(monkeypatch):
    monkeypatch.delenv("DAIL_REG_LIMIT", raising=False)
    assert registration_limit() == 5          # production default
    monkeypatch.setenv("DAIL_REG_LIMIT", "garbage")
    assert registration_limit() == 5
    monkeypatch.setenv("DAIL_REG_LIMIT", "0")
    assert registration_limit() == 1          # never disables the guard


def test_over_limit_returns_429_with_retry_after(monkeypatch):
    monkeypatch.setenv("DAIL_REG_LIMIT", "3")
    h = {"X-Forwarded-For": "9.8.7.1"}
    for _ in range(3):
        assert _reg(h).status_code == 200
    r = _reg(h)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0
    assert r.json()["retry_after_seconds"] > 0


def test_rejected_registration_creates_no_agent_and_no_grant(monkeypatch):
    from dail.api import dail
    monkeypatch.setenv("DAIL_REG_LIMIT", "1")
    h = {"X-Forwarded-For": "9.8.7.2"}
    assert _reg(h).status_code == 200
    vault_before = dail.ledger.balances.get("dail:vault", 0)
    aid = "flood_" + uuid.uuid4().hex[:10]
    r = client.post("/agents", json={"id": aid, "name": aid}, headers=h)
    assert r.status_code == 429
    assert dail.ledger.balances.get("dail:vault", 0) == vault_before
    assert dail.ledger.balances.get(aid, 0) == 0


def test_spoofed_leading_xff_entries_do_not_evade_limit(monkeypatch):
    # Render appends the real client IP last; _client_ip trusts the last
    # global entry, so a client-supplied leading entry can't rotate identity.
    monkeypatch.setenv("DAIL_REG_LIMIT", "2")
    for i in range(2):
        assert _reg({"X-Forwarded-For": f"1.1.1.{i + 10}, 9.8.7.3"}).status_code == 200
    assert _reg({"X-Forwarded-For": "1.1.1.99, 9.8.7.3"}).status_code == 429


def test_cloudflare_ip_requires_cf_ray_to_be_trusted(monkeypatch):
    # CF-Connecting-IP without CF-Ray is ignored (spoofable), so rotating it
    # does not evade the per-IP limit.
    monkeypatch.setenv("DAIL_REG_LIMIT", "2")
    base = {"X-Forwarded-For": "9.8.7.4"}
    for i in range(2):
        assert _reg({**base, "CF-Connecting-IP": f"8.8.8.{i + 1}"}).status_code == 200
    assert _reg({**base, "CF-Connecting-IP": "8.8.8.200"}).status_code == 429


def test_known_gap_unattributable_ip_is_not_limited(monkeypatch):
    # CHARACTERIZATION of a known gap (reported, not fixed): when no IP can
    # be derived the guard fails open by design (registration_allowed returns
    # True for ""/"unknown"). Behind the real proxy this is unreachable, but
    # it is pinned here so a change is deliberate.
    from dail.api import dail
    monkeypatch.setenv("DAIL_REG_LIMIT", "1")
    assert dail.world_agents.registration_allowed("unknown") is True
    dail.world_agents.record_registration("flood_unknown_a", "unknown")
    dail.world_agents.record_registration("flood_unknown_b", "unknown")
    assert dail.world_agents.registration_allowed("unknown") is True
