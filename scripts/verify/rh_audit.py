"""RH audit checker: verify a manifest of checks against a LOCAL file tree.

Usage:
    python scripts/verify/rh_audit.py --tree <dir> --manifest <manifest.json> [--json-out out.json]

Never touches the network, .git/config, or git remotes. Repo owner/tag are
verified only from <tree>/repo.json; if absent they are reported UNVERIFIED.

Exit codes: 0 = no FAIL (UNVERIFIED allowed), 1 = any FAIL, 2 = usage/input error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PASS, FAIL, UNVERIFIED = "PASS", "FAIL", "UNVERIFIED"


def _result(kind: str, label: str, status: str, detail: str = "", **extra) -> dict:
    return {"kind": kind, "label": label, "status": status, "detail": detail, **extra}


def _inside(tree: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(tree.resolve())
        return True
    except ValueError:
        return False


def check_files(tree: Path, files: list) -> list[dict]:
    out = []
    for rel in files:
        p = tree / str(rel)
        ok = _inside(tree, p) and p.is_file()
        out.append(_result("file", str(rel), PASS if ok else FAIL,
                           "exists" if ok else "missing"))
    return out


def check_citation(tree: Path, c: dict) -> dict:
    rel, line, needle = c.get("file"), c.get("line"), c.get("contains")
    label = f"{rel}:{line}"
    if not isinstance(rel, str) or not isinstance(line, int) or isinstance(line, bool) \
            or not isinstance(needle, str):
        return _result("citation", label, FAIL, "malformed citation entry")
    p = tree / rel
    if not (_inside(tree, p) and p.is_file()):
        return _result("citation", label, FAIL, "file missing")
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    if line < 1 or line > len(lines):
        return _result("citation", label, FAIL,
                       f"line out of range (file has {len(lines)} lines)")
    if needle in lines[line - 1]:
        return _result("citation", label, PASS, f"contains {needle!r}")
    return _result("citation", label, FAIL, f"line does not contain {needle!r}")


def _expand_scope(tree: Path, scope: list) -> list[Path]:
    found: dict[Path, None] = {}
    for s in scope:
        direct = tree / s
        if _inside(tree, direct) and direct.is_file():
            found[direct] = None
        elif _inside(tree, direct) and direct.is_dir():
            for q in sorted(direct.rglob("*")):
                if q.is_file():
                    found[q] = None
        else:
            for q in sorted(tree.glob(s)):
                if q.is_file() and _inside(tree, q):
                    found[q] = None
    return list(found)


def check_zero_hits(tree: Path, z: dict) -> dict:
    label = str(z.get("label") or z.get("pattern", "?"))
    try:
        rx = re.compile(z["pattern"])
        scope = z["scope"]
        if isinstance(scope, str):
            scope = [scope]
        files = _expand_scope(tree, scope)
    except (KeyError, re.error, TypeError, ValueError, NotImplementedError) as e:
        return _result("zero_hits", label, FAIL, f"malformed entry: {e}")
    if not files:
        return _result("zero_hits", label, FAIL, "scope matched no files", hits=0)
    hits = []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace").splitlines()
        for n, line in enumerate(text, 1):
            for _ in rx.finditer(line):
                hits.append(f"{f.relative_to(tree).as_posix()}:{n}")
    if hits:
        return _result("zero_hits", label, FAIL,
                       f"{len(hits)} hit(s): " + ", ".join(hits[:10]), hits=len(hits))
    return _result("zero_hits", label, PASS, f"0 hits in {len(files)} file(s)", hits=0)


def check_repo(tree: Path, repo: dict) -> dict:
    rj = tree / "repo.json"
    if not rj.is_file():
        return _result("repo", "repo", UNVERIFIED, "repo.json absent in tree")
    try:
        actual = json.loads(rj.read_text(encoding="utf-8"))
        if not isinstance(actual, dict):
            raise ValueError("not an object")
    except (ValueError, OSError) as e:
        return _result("repo", "repo", FAIL, f"repo.json unreadable: {e}")
    bad = [f"{k}: expected {repo[k]!r}, got {actual.get(k)!r}"
           for k in ("owner", "tag") if k in repo and actual.get(k) != repo[k]]
    if bad:
        return _result("repo", "repo", FAIL, "; ".join(bad))
    return _result("repo", "repo", PASS, "owner/tag match repo.json")


def run_checks(tree: Path, manifest: dict) -> dict:
    results: list[dict] = []
    results += check_files(tree, manifest.get("files", []))
    results += [check_citation(tree, c) for c in manifest.get("citations", [])]
    results += [check_zero_hits(tree, z) for z in manifest.get("zero_hits", [])]
    if manifest.get("repo"):
        results.append(check_repo(tree, manifest["repo"]))
    fails = [r for r in results if r["status"] == FAIL]
    unv = [r for r in results if r["status"] == UNVERIFIED]
    return {"verdict": "fail" if fails else "pass", "results": results,
            "n_pass": sum(r["status"] == PASS for r in results),
            "n_fail": len(fails), "n_unverified": len(unv),
            "unverified": [r["label"] for r in unv]}


def _validate_manifest(manifest) -> None:
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    for key in ("files", "citations", "zero_hits"):
        if key in manifest and not isinstance(manifest[key], list):
            raise ValueError(f"{key!r} must be a list")
    for c in manifest.get("citations", []):
        if not isinstance(c, dict):
            raise ValueError("citations entries must be objects")
    for z in manifest.get("zero_hits", []):
        if not isinstance(z, dict):
            raise ValueError("zero_hits entries must be objects")
    if "repo" in manifest and not isinstance(manifest["repo"], dict):
        raise ValueError("'repo' must be an object")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="RH audit checker (local files only)")
    ap.add_argument("--tree", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--json-out")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    tree = Path(args.tree)
    if not tree.is_dir():
        print(f"error: tree not found: {tree}", file=sys.stderr)
        return 2
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        _validate_manifest(manifest)
    except (OSError, ValueError) as e:
        print(f"error: bad manifest: {e}", file=sys.stderr)
        return 2
    summary = run_checks(tree, manifest)
    for r in summary["results"]:
        print(f"{r['status']:<10} [{r['kind']}] {r['label']} - {r['detail']}")
    print(f"VERDICT: {summary['verdict'].upper()} (pass={summary['n_pass']} "
          f"fail={summary['n_fail']} unverified={summary['n_unverified']})")
    if summary["unverified"]:
        print("UNVERIFIED: " + ", ".join(summary["unverified"]))
    if args.json_out:
        try:
            Path(args.json_out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        except OSError as e:
            print(f"error: cannot write json-out: {e}", file=sys.stderr)
            return 2
    return 1 if summary["n_fail"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
