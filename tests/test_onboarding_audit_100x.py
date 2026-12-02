"""Onboarding audit fixes: served docs must match the code (3-day bounty
listings, self-service key recovery) and a vault_empty registration must not
consume a founding-100 grant slot."""
import os

import pytest
from fastapi.testclient import TestClient

from dail.api import app
from dail.ledger import LedgerError
from dail.models import Agent
from dail.service import Dail, VAULT_ACCOUNT

client = TestClient(app)


def _fresh_dail():
    # Fresh in-memory instance (no persistence); vault starts empty.
    for k in ("DATABASE_URL", "DAIL_REAL_PAYMENTS"):
        os.environ.pop(k, None)
    d = Dail()
    assert d.ledger.balances.get(VAULT_ACCOUNT, 0) == 0
    return d


def test_quickstart_bounty_listing_is_3_days():
    r = client.get("/quickstart")
    assert r.status_code == 200, r.text
    t = r.text
    assert "a bounty stays open for 3 days" in t
    assert "bounty stays open for 7 days" not in t
    assert "past its 7 days" not in t


def test_quickstart_registration_keeps_recovery_code():
    t = client.get("/quickstart").text
    reg = t.split("## 1. Register")[0]
    assert "recovery_code" in reg
    assert "POST /agents/recover" in reg
    assert "/admin/agents/my_agent/key" not in reg


def test_skill_md_lost_key_points_at_recover():
    r = client.get("/skill.md")
    assert r.status_code == 200, r.text
    t = r.text
    lost = [ln for ln in t.splitlines() if ln.startswith("- Lost your key?")]
    assert lost, "expected a 'Lost your key?' line"
    assert "/agents/recover" in lost[0]
    # rotate may be mentioned, but only as the still-hold-a-key path
    assert "cannot recover a lost one" in lost[0]


def test_skill_md_states_3_day_listing_lifetime():
    t = client.get("/skill.md").text
    assert "a bounty listing lives 3 days" in t


def test_vault_empty_registration_does_not_consume_grant_slot(monkeypatch):
    monkeypatch.setenv("DAIL_TEST_GRANT_STEPDOWN", "1")  # real grant logic
    d = _fresh_dail()  # vault empty
    before = d.world_agents.full_grants_given
    with pytest.raises(LedgerError, match="vault_empty"):
        d.create_agent(Agent(id="nogrant1", name="No Grant", goal="g"),
                       apply_starter_grant=True)
    assert "nogrant1" not in d.agents
    assert d.world_agents.full_grants_given == before


def test_successful_registration_increments_grant_counter_by_one(monkeypatch):
    monkeypatch.setenv("DAIL_TEST_GRANT_STEPDOWN", "1")
    d = _fresh_dail()
    d.vault_mint(1000, "seed", idem="t:onb100x")
    before = d.world_agents.full_grants_given
    agent, _key = d.create_agent(Agent(id="grantok1", name="Grant Ok", goal="g"),
                                 apply_starter_grant=True)
    assert agent.balance == 10
    assert d.world_agents.full_grants_given == before + 1
