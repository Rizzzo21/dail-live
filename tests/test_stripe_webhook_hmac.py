"""Stripe webhook signature verification against the REAL stripe library.

test_payment_safety.py swaps in a fake `stripe` whose construct_event just
string-compares the header, so it never exercises real HMAC checking. This
module builds a private app instance with the genuine stripe SDK and a
TEST-ONLY webhook secret (never a real one), signs payloads the way Stripe
does (t=<ts>,v1=HMAC-SHA256(secret, "<ts>.<payload>")), and proves:
  * a correctly signed event is accepted,
  * a forged/wrong-secret, tampered, stale, malformed, or missing signature
    is rejected with 400 and never reaches the handlers.
"""
import hashlib
import hmac
import json
import os
import sys
import time

import pytest

TEST_SECRET = "whsec_test_only_not_a_real_secret"

_ENV = {
    "DAIL_REAL_PAYMENTS": "true",
    "STRIPE_SECRET_KEY": "sk_test_not_a_real_key",
    "STRIPE_WEBHOOK_SECRET": TEST_SECRET,
    "DAIL_PER_USD": "1",
    "DAIL_ADMIN_KEY": "test-admin-key",
}


def _is_dail(m):
    return m == "dail" or m.startswith("dail.")


def _is_stripe(m):
    return m == "stripe" or m.startswith("stripe.")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db = tmp_path_factory.mktemp("whsec") / "webhook.db"
    env = dict(_ENV, DATABASE_URL=f"sqlite:///{db}")
    saved_env = {k: os.environ.get(k) for k in env}
    saved_mods = {m: sys.modules.pop(m) for m in list(sys.modules)
                  if _is_dail(m) or _is_stripe(m)}
    os.environ.update(env)
    try:
        try:
            import stripe  # genuine SDK (any fake was popped above)
        except ImportError:
            pytest.skip("stripe SDK not installed")
        if not hasattr(stripe, "WebhookSignature"):
            pytest.skip("stripe module is not the real SDK")
        from fastapi.testclient import TestClient
        import dail.api as api_module
        assert api_module.production_payments.ready, "payment rail not ready in test env"
        yield TestClient(api_module.app)
    finally:
        for m in [m for m in list(sys.modules) if _is_dail(m) or _is_stripe(m)]:
            del sys.modules[m]
        sys.modules.update(saved_mods)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _event(etype="ping.test.unhandled", eid="evt_hmac_1"):
    return json.dumps({"id": eid, "type": etype,
                       "data": {"object": {"id": "cs_test_hmac"}}}).encode()


def _sign(payload, secret=TEST_SECRET, ts=None):
    ts = int(time.time()) if ts is None else ts
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256)
    return f"t={ts},v1={mac.hexdigest()}"


def _post(client, payload, sig, path="/payments/webhook"):
    headers = {"stripe-signature": sig} if sig is not None else {}
    return client.post(path, content=payload, headers=headers)


def test_correctly_signed_webhook_is_accepted(client):
    body = _event(eid="evt_hmac_ok")
    r = _post(client, body, _sign(body))
    assert r.status_code == 200, r.text
    assert r.json()["received"] is True


def test_correctly_signed_webhook_accepted_on_stripe_alias(client):
    body = _event(eid="evt_hmac_ok_alias")
    r = _post(client, body, _sign(body), path="/stripe/webhook")
    assert r.status_code == 200, r.text


def test_forged_signature_wrong_secret_is_rejected(client):
    body = _event(eid="evt_hmac_forged")
    r = _post(client, body, _sign(body, secret="whsec_attacker_guess"))
    assert r.status_code == 400
    assert r.json()["detail"] == "invalid webhook signature"


def test_forged_paid_event_is_rejected(client):
    body = _event("checkout.session.completed", eid="evt_hmac_forged_paid")
    r = _post(client, body, _sign(body, secret="whsec_attacker_guess"))
    assert r.status_code == 400


def test_tampered_payload_is_rejected(client):
    body = _event(eid="evt_hmac_tamper")
    sig = _sign(body)
    r = _post(client, body.replace(b"cs_test_hmac", b"cs_test_evil"), sig)
    assert r.status_code == 400


def test_stale_timestamp_replay_is_rejected(client):
    body = _event(eid="evt_hmac_stale")
    r = _post(client, body, _sign(body, ts=int(time.time()) - 3600))
    assert r.status_code == 400


@pytest.mark.parametrize("sig", [None, "", "garbage", "t=1,v1=", "v1=deadbeef"])
def test_missing_or_malformed_signature_is_rejected(client, sig):
    r = _post(client, _event(eid="evt_hmac_malformed"), sig)
    assert r.status_code == 400
