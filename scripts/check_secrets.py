#!/usr/bin/env python3
"""Fail if any tracked file contains a credential-looking string.

Usage:
  scripts/check_secrets.py            scan every tracked file (CI)
  scripts/check_secrets.py FILE ...   scan only the given files (pre-commit)

Reuses the patterns in dail/credscan.py plus a few file-only patterns
(hard-coded password/secret assignments). Output names file, line and kind
only -- never the matched value. A line containing `secret-scan: allow`
is skipped (use for deliberate test fixtures; keep them obviously fake).
"""
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("credscan", ROOT / "dail" / "credscan.py")
credscan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(credscan)

EXTRA = {
    "hard-coded secret assignment": re.compile(
        r"""(?ix)\b(?:password|passwd|secret|api[_-]?key|auth[_-]?token|access[_-]?token)
        \w*\s*[:=]\s*["'](?!<|\$|\{|your|example|changeme|xxx|test|dummy|fake|placeholder)
        [A-Za-z0-9/+_\-.=]{16,}["']"""),
    "database URL with password": re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^\s:@/]+:[^\s:@/<>${}]{4,}@"),
}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".whl", ".woff", ".woff2"}
# Vendored / generated trees: third-party packages ship their own test
# fixtures (e.g. private-key blocks in PyCryptodome self-tests) that are
# not our secrets. The repo tracks a .venv; never scan it.
SKIP_DIRS = {".venv", ".git", "__pycache__", "node_modules", ".tox", ".mypy_cache"}
ALLOW = "secret-scan: allow"


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True,
                         capture_output=True).stdout.decode()
    return [p for p in out.split("\0")
            if p and p.split("/")[0] not in SKIP_DIRS]


def scan(path):
    p = ROOT / path
    if p.suffix.lower() in SKIP_SUFFIXES or not p.is_file():
        return []
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if ALLOW in line:
            continue
        kind = credscan.find_credential(line)
        if not kind:
            for k, rx in EXTRA.items():
                if rx.search(line):
                    kind = k
                    break
        if kind:
            hits.append((path, n, kind))
    return hits


def main(argv):
    files = argv or tracked_files()
    hits = [h for f in files for h in scan(f)]
    for path, n, kind in hits:
        print(f"{path}:{n}: possible {kind}")
    if hits:
        print(f"\n{len(hits)} possible secret(s) found. Remove them, rotate if real, "
              f"or mark a deliberate fake fixture with '{ALLOW}'.", file=sys.stderr)
        return 1
    print("check_secrets: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
