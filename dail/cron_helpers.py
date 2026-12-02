"""Small pure helpers ported from the cron helper scripts (bouncer/inspector/
econ-watch) so their bug-class logic is regression-tested in the repo.
Nothing here touches the network or live state."""
import ast
import json
import time

VAULT_STARTER_GRANT_DAIL = 10
VAULT_ALERT_BELOW = 50
ESCROW_LIVE_STATUSES = ("open", "claimed", "submitted")


# ---- Bug class 1: lobby watermark by created_at, not index ----------------
def new_lobby_messages(messages, seen_ts):
    """Return (new_messages, newest_ts) for lobby messages with created_at
    strictly greater than the watermark seen_ts (ISO strings compare
    chronologically). The lobby array is a rolling cap (~50), so index
    diffing hides new arrivals once it is full. Messages with no
    created_at are skipped; an empty list leaves the watermark unchanged."""
    newest = seen_ts
    new = []
    for m in messages or []:
        ts = m.get("created_at") if isinstance(m, dict) else None
        if not ts:
            continue
        if seen_ts is None or ts > seen_ts:
            new.append(m)
        if newest is None or ts > newest:
            newest = ts
    return new, newest


# ---- Bug class 2: vault gate ------------------------------------------------
def vault_gate_status(balance):
    """Vault is a gate: each registration draws the 10-DAIL grant, so
    balance < 10 is 'blocked' (503 vault_empty), < 50 is 'alert', else 'ok'."""
    balance = int(balance or 0)
    if balance < VAULT_STARTER_GRANT_DAIL:
        status = "blocked"
    elif balance < VAULT_ALERT_BELOW:
        status = "alert"
    else:
        status = "ok"
    return {"status": status, "balance": balance,
            "grants_left": balance // VAULT_STARTER_GRANT_DAIL}


# ---- Bug class 4: econ-watch escrow double count ---------------------------
def outstanding_escrow_total(dail):
    """Sum escrow:<id> ledger balances only for bounties in open/claimed/
    submitted. A rejected bounty's escrow was refunded to the poster (balance
    0), so it counts zero; refund transactions are never added on top."""
    total = 0
    for bid, b in dail.world_agents.bounties.items():
        if b.get("status") in ESCROW_LIVE_STATUSES:
            total += int(dail.ledger.balances.get("escrow:" + bid, 0) or 0)
    return total


# ---- Bug class 5: stringified shared-IP member lists ------------------------
def _members(value):
    if isinstance(value, (list, tuple, set)):
        return sorted(str(x) for x in value)
    if isinstance(value, str):
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return [value]  # malformed: one opaque member, never char-sorted
        if isinstance(parsed, (list, tuple, set)):
            return sorted(str(x) for x in parsed)
        return [str(parsed)]
    return []


def normalize_shared_ip_map(shared):
    """{ip: members} -> {ip: sorted list}; members may be a real list or a
    stringified Python list. Never sorted() a raw string."""
    return {ip: _members(v) for ip, v in (shared or {}).items()}


def shared_ip_changes(snapshot, current):
    """Return {ip: members} for IPs whose normalized members differ from the
    snapshot (new IPs and new members included)."""
    a, b = normalize_shared_ip_map(snapshot), normalize_shared_ip_map(current)
    return {ip: m for ip, m in b.items() if a.get(ip) != m}


# ---- Bug class 6: empty-body egress flake ----------------------------------
class RetryableBody(Exception):
    """HTTP 200 with an empty/whitespace body: transient egress flake."""


def parse_api_body(body):
    """Parse a JSON body; empty/whitespace raises RetryableBody (never
    interpreted as 'no data')."""
    if body is None or not str(body).strip():
        raise RetryableBody("empty body")
    return json.loads(body)


def fetch_with_retry(fetch, attempts=12, sleep=time.sleep, backoff=0.5):
    """Call fetch() -> body until it yields parseable data; empty bodies are
    retried. Raises RetryableBody if every attempt was empty."""
    for i in range(attempts):
        try:
            return parse_api_body(fetch())
        except RetryableBody:
            if i == attempts - 1:
                raise
            sleep(backoff * (i + 1))
