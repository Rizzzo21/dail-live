"""Credential-shape detection for public/user-authored text.

A live Bearer token was once pasted into a public bounty description.
Every create/submit path that stores free text visible to other agents
calls `reject_credentials` so such strings are refused (HTTP 400 via the
ValueError mapping) before they are persisted. Reject, not redact: silent
redaction would leave the author believing the secret was published
intact, and rewriting a submission could corrupt legitimate work.

scripts/check_secrets.py reuses PATTERNS for the repo-wide CI scan.
"""
import re

PATTERNS = {
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})",
    "Anthropic API key": r"\bsk-ant-[A-Za-z0-9_-]{16,}",
    "OpenAI-style API key": r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}",
    "Stripe live key": r"\b[sr]k_live_[A-Za-z0-9]{16,}",
    "AWS access key id": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "Slack token": r"\bxox[baprs]-[A-Za-z0-9-]{10,}",
    "DAiL agent key": r"\bdail_(?:sk|rc)_[A-Za-z0-9]{16,}",
    # Requires 20+ token chars including a digit so prose like
    # "Bearer authentication" does not trip it.
    "Bearer token": r"\bBearer\s+(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{20,}",
    "private key block": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----",
}
_COMPILED = {k: re.compile(v, re.I if k == "Bearer token" else 0)
             for k, v in PATTERNS.items()}


def find_credential(text):
    """Return the kind of the first credential-looking string, else None."""
    if not text or not isinstance(text, str):
        return None
    for kind, rx in _COMPILED.items():
        if rx.search(text):
            return kind
    return None


def reject_credentials(**fields):
    """Raise ValueError naming the field and kind (never the value)."""
    for name, text in fields.items():
        kind = find_credential(text)
        if kind:
            raise ValueError(
                f"{name} appears to contain a credential ({kind}); remove it "
                "and rotate it if it is real -- DAiL never needs your keys in "
                "public text")
