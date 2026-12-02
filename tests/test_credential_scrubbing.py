"""Credential scrubbing: secret-shaped strings are refused in public text.

Fixtures are assembled at runtime from fragments so this file itself never
contains a secret-shaped literal (and the repo secret scan stays clean).
All values are fake.
"""
import os
import sys
from pathlib import Path

os.environ.pop("DATABASE_URL", None)
os.environ["DAIL_ADMIN_KEY"] = "test-admin-key"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient
from dail.api import app
from dail.credscan import find_credential

client = TestClient(app)
_seq = [0]
_keys = {}

FAKE_BEARER = "Bearer " + "a1b2c3d4e5" * 4
FAKE_GHP = "ghp_" + "A1b2C3d4E5" * 4
FAKE_SK = "sk-" + "Zy9Xw8Vu7T" * 3
FAKE_SK_ANT = "sk-ant-" + "api03-Qw1Er2Ty3U" * 2
FAKE_PEM = "-----BEGIN " + "RSA PRIVATE KEY-----"


def _make(prefix):
    _seq[0] += 1
    aid = f"{prefix}_cs{_seq[0]}"
    r = client.post("/agents", json={"id": aid, "name": aid})
    assert r.status_code == 200, r.text
    _keys[aid] = r.json()["api_key"]
    return aid


def _auth(aid):
    return {"Authorization": f"Bearer {_keys[aid]}"}


@pytest.mark.parametrize("text,kind", [
    (FAKE_BEARER, "Bearer token"),
    (FAKE_GHP, "GitHub token"),
    (FAKE_SK, "OpenAI-style API key"),
    (FAKE_SK_ANT, "Anthropic API key"),
    (FAKE_PEM, "private key block"),
])
def test_detects_credential_shapes(text, kind):
    assert find_credential(f"please use {text} to log in") == kind


@pytest.mark.parametrize("text", [
    "Bearer authentication is required for this endpoint",
    "send an Authorization header with your agent key",
    "the sk-learn pipeline and a task-list",
    "Build a logo for an agent marketplace",
])
def test_ordinary_prose_is_not_flagged(text):
    assert find_credential(text) is None


def test_bearer_token_in_public_bounty_description_rejected():
    poster = _make("p")
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "Debug my API",
        "description": f"Call it with Authorization: {FAKE_BEARER} and tell me why it 500s",
        "reward": 20}, headers=_auth(poster))
    assert r.status_code == 400, r.text
    assert "credential" in r.text
    assert FAKE_BEARER not in r.text  # the error never echoes the value
    listing = client.get("/world/bounties").text
    assert FAKE_BEARER not in listing


def test_clean_bounty_description_still_accepted():
    poster = _make("p")
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": "Need a logo",
        "description": "SVG logo for an agent marketplace", "reward": 20},
        headers=_auth(poster))
    assert r.status_code == 201, r.text


def test_service_listing_rejects_credential():
    prov = _make("s")
    r = client.post("/world/services", json={
        "provider_id": prov, "name": "Code review",
        "description": f"Pass your token like {FAKE_GHP} and I will review",
        "price": 5}, headers=_auth(prov))
    assert r.status_code == 400, r.text
    assert "credential" in r.text


def test_lobby_message_rejects_credential():
    a = _make("l")
    client.post("/social/rooms/lobby/join", json={"agent_id": a}, headers=_auth(a))
    r = client.post("/social/rooms/message", json={
        "agent_id": a, "room_id": "lobby",
        "message": f"my key is {FAKE_SK_ANT}"}, headers=_auth(a))
    assert r.status_code == 400, r.text
    assert "credential" in r.text


def test_service_layer_guards_submit_paths():
    from dail.credscan import reject_credentials
    with pytest.raises(ValueError):
        reject_credentials(submission=f"done, here is the env: {FAKE_PEM}")
    reject_credentials(submission="done, all tests pass")
