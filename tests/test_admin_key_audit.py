"""Admin-key audit (batch F, item 15).

Proves a wrong/missing/non-ASCII admin key is rejected on every admin route,
that the bouncer key and agent keys never pass the admin gate, and that no
handler calls _require_admin without the gate also classifying it admin.
"""
import inspect
import os
import sys
from pathlib import Path

os.environ.pop("DAIL_REAL_PAYMENTS", None)
os.environ.pop("DATABASE_URL", None)
os.environ["DAIL_ADMIN_KEY"] = "test-admin-key"
os.environ["DAIL_BOUNCER_KEY"] = "test-bouncer-key"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from dail.api import app, _classify

client = TestClient(app)


def _admin_routes():
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute):
            for m in r.methods - {"HEAD", "OPTIONS"}:
                if _classify(m, r.path) == "admin":
                    out.append((m, r.path))
    return out


def _fill(path):
    import re
    return re.sub(r"\{[^}]+\}", "x", path)


def test_there_are_admin_routes():
    assert len(_admin_routes()) > 20


def test_wrong_missing_and_foreign_keys_rejected_on_every_admin_route():
    for m, p in _admin_routes():
        url = _fill(p)
        for label, headers in [
            ("missing", {}),
            ("wrong", {"X-DAIL-Admin-Key": "wrong-key"}),
            ("prefix", {"X-DAIL-Admin-Key": "test-admin-ke"}),
            ("bouncer-key-as-admin", {"X-DAIL-Admin-Key": "test-bouncer-key"}),
            ("bouncer-header", {"X-DAIL-Bouncer-Key": "test-bouncer-key"}),
            ("bearer-admin-key", {"Authorization": "Bearer test-admin-key"}),
        ]:
            r = client.request(m, url, headers=headers)
            assert r.status_code == 403, (m, p, label, r.status_code)


def test_non_ascii_admin_key_is_rejected_not_500():
    # hmac.compare_digest(str, str) raises TypeError on non-ASCII; the gate
    # must reject cleanly instead of crashing.
    r = client.post("/world/tick", headers={"X-DAIL-Admin-Key": "café".encode("latin-1")})
    assert r.status_code == 403
    r = client.get("/ledger/x", headers={"X-DAIL-Admin-Key": "café".encode("latin-1")})
    assert r.status_code in (401, 403)


def test_correct_admin_key_passes_the_gate():
    r = client.post("/world/tick", headers={"X-DAIL-Admin-Key": "test-admin-key"})
    assert r.status_code != 403 and r.status_code != 401


def test_unset_admin_key_never_matches_empty_header(monkeypatch):
    monkeypatch.delenv("DAIL_ADMIN_KEY", raising=False)
    for hdrs in ({}, {"X-DAIL-Admin-Key": ""}):
        r = client.post("/world/tick", headers=hdrs)
        assert r.status_code == 403


def test_every_handler_level_admin_check_is_also_gated():
    """No route may rely on _require_admin alone while the gate classifies it
    as an agent route (which would let any agent key reach the handler)."""
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        if "_require_admin(" not in inspect.getsource(r.endpoint):
            continue
        for m in r.methods - {"HEAD", "OPTIONS"}:
            assert _classify(m, r.path) == "admin", (m, r.path)
