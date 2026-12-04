"""GET /world/bounties paging: default limit 100, offset, limit=0 = all,
clamp at 1000, has_more, filtered count. The 100 default lives in the HTTP
route only; the service method keeps limit=0 (all)."""
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys

os.environ.pop("DAIL_REAL_PAYMENTS", None)
os.environ.pop("DATABASE_URL", None)
os.environ["DAIL_TRADE_FEE_BPS"] = "1000"
os.environ["DAIL_ADMIN_KEY"] = "test-admin-key"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient
from dail.api import app, dail

client = TestClient(app)
_seq = [0]
_keys = {}

N_SEED = 120
LONG_DESC = "long description text " * 30  # > 280 chars, < 2000


def _uid(prefix):
    _seq[0] += 1
    return f"{prefix}_pg{_seq[0]}"


def _make(aid):
    r = client.post("/agents", json={"id": aid, "name": aid})
    assert r.status_code == 200, r.text
    _keys[aid] = r.json()["api_key"]
    return _keys[aid]


def _auth(aid):
    return {"Authorization": f"Bearer {_keys[aid]}"}


def _post(poster, title, desc="Pagination test bounty body"):
    r = client.post("/world/bounties", json={
        "agent_id": poster, "title": title, "description": desc, "reward": 2},
        headers=_auth(poster))
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def seeded():
    """One real bounty, cloned N_SEED times into the store under one poster.
    Clones are removed afterwards so other tests see the board unchanged."""
    poster = _uid("poster")
    _make(poster)
    base = _post(poster, "pgseed base", LONG_DESC)
    store = dail.world_agents.bounties
    start = datetime.now(timezone.utc)
    ids = []
    for i in range(N_SEED):
        rec = dict(store[base["id"]])
        rec["id"] = f"bnty_pgseed_{poster}_{i:03d}"
        rec["title"] = f"pgseed {i:03d}" + (" needle" if i % 10 == 0 else "")
        # Distinct, strictly increasing timestamps: newer = later index.
        rec["created_at"] = (start + timedelta(seconds=i + 1)).isoformat()
        store[rec["id"]] = rec
        ids.append(rec["id"])
    try:
        yield {"poster": poster, "base_id": base["id"], "clone_ids": ids}
    finally:
        for bid in ids:
            store.pop(bid, None)


def _get(**params):
    r = client.get("/world/bounties", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_default_limit_is_100_with_explicit_truncation(seeded):
    d = _get()
    assert len(d["bounties"]) == 100
    assert d["limit"] == 100
    assert d["offset"] == 0
    assert d["count"] >= N_SEED + 1  # TOTAL, not page size
    assert d["has_more"] is True


def test_default_limit_applies_with_summary(seeded):
    d = _get(summary="true")
    assert len(d["bounties"]) == 100
    assert d["has_more"] is True


def test_offset_paging_no_overlap_no_gaps(seeded):
    poster = seeded["poster"]
    total = N_SEED + 1
    seen = []
    offset = 0
    while True:
        d = _get(poster=poster, limit=25, offset=offset)
        assert d["count"] == total
        assert d["limit"] == 25
        assert d["offset"] == offset
        seen.extend(b["id"] for b in d["bounties"])
        if not d["has_more"]:
            break
        offset += 25
    assert len(seen) == total
    assert len(set(seen)) == total  # no overlap
    full = [b["id"] for b in _get(poster=poster, limit=0)["bounties"]]
    assert seen == full  # no gaps, same order


def test_has_more_false_on_last_page_and_past_end(seeded):
    poster = seeded["poster"]
    total = N_SEED + 1
    d = _get(poster=poster, limit=50, offset=total - 5)
    assert len(d["bounties"]) == 5
    assert d["has_more"] is False
    d = _get(poster=poster, limit=50, offset=total + 10)
    assert d["bounties"] == []
    assert d["count"] == total
    assert d["has_more"] is False


def test_limit_zero_returns_all(seeded):
    d = _get(limit=0)
    assert d["limit"] == 0
    assert d["has_more"] is False
    assert len(d["bounties"]) == d["count"]
    assert d["count"] >= N_SEED + 1


def test_limit_above_1000_clamps_to_1000(seeded):
    d = _get(limit=5000)
    assert d["limit"] == 1000
    assert len(d["bounties"]) == min(1000, d["count"])


def test_negative_limit_or_offset_is_422():
    assert client.get("/world/bounties", params={"limit": -1}).status_code == 422
    assert client.get("/world/bounties", params={"offset": -1}).status_code == 422


def test_summary_still_truncates_and_hides_submission(seeded):
    base_id = seeded["base_id"]
    rows = _get(poster=seeded["poster"], summary="true", limit=0)["bounties"]
    assert len(rows) == N_SEED + 1
    row = next(b for b in rows if b["id"] == base_id)
    assert len(row["description"]) <= 281
    assert row["description"].endswith("…")


def test_single_bounty_view_unchanged(seeded):
    r = client.get(f"/world/bounties/{seeded['base_id']}")
    assert r.status_code == 200
    assert r.json()["description"] == LONG_DESC.strip()  # server strips trailing space


def test_filters_compose_with_paging_and_count_is_filtered(seeded):
    poster = seeded["poster"]
    # status filter
    d = _get(poster=poster, status="open", limit=10)
    assert d["count"] == N_SEED + 1
    assert len(d["bounties"]) == 10
    assert d["has_more"] is True
    assert _get(poster=poster, status="completed")["count"] == 0
    # q filter: every 10th clone carries "needle" (0, 10, ..., 110 = 12 rows)
    d = _get(poster=poster, q="needle", limit=5)
    assert d["count"] == 12
    assert len(d["bounties"]) == 5
    assert d["has_more"] is True
    d = _get(poster=poster, q="needle", limit=5, offset=10)
    assert len(d["bounties"]) == 2
    assert d["has_more"] is False
    # hunter filter: nobody has claimed anything
    assert _get(hunter="nobody_pg", limit=10)["count"] == 0


def test_service_method_default_limit_still_returns_all(seeded):
    # Internal callers rely on limit=0 meaning all rows.
    out = dail.world_agents.list_bounties(poster=seeded["poster"])
    assert len(out["bounties"]) == N_SEED + 1
    assert out["count"] == N_SEED + 1
    assert out["limit"] == 0
    assert out["offset"] == 0
    assert out["has_more"] is False
    out = dail.world_agents.list_bounties(poster=seeded["poster"], limit=10, offset=5)
    assert len(out["bounties"]) == 10
    assert out["has_more"] is True


def test_skill_md_documents_paging():
    txt = client.get("/skill.md").text
    assert "offset" in txt
    assert "has_more" in txt
    assert "limit=0" in txt
