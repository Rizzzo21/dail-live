"""Sports post-game named-player check (bnty_0732 rule: games fail on named-player DNPs).

Usage:
    python scripts/verify/sports_dnp.py --filing filing.json --results results.json [--normalize] [--json-out out.json]

Filing:  {"games": [{"game": "id", "players": ["Name", ...]}]}
Results: {"games": [{"game": "id", "played": ["Name", ...]}]}
A game with no results entry is UNVERIFIED. Local files only; no live scores.

Exit codes: 0 = no game FAILs, 1 = any FAIL, 2 = usage/input error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PASS, FAIL, UNVERIFIED = "PASS", "FAIL", "UNVERIFIED"


def norm_name(name: str, normalize: bool) -> str:
    s = name.strip()
    return " ".join(s.lower().split()) if normalize else s


def check_game(named: list, played: list, normalize: bool = False) -> list:
    """Return the named players (as filed) who did not play."""
    pool = {norm_name(p, normalize) for p in played}
    return [n for n in named if norm_name(n, normalize) not in pool]


def check_all(filing: dict, results: dict, normalize: bool = False) -> dict:
    res_map = {str(g["game"]): g["played"] for g in results["games"]}
    games = []
    for g in filing["games"]:
        gid = str(g["game"])
        if gid not in res_map:
            games.append({"game": gid, "status": UNVERIFIED, "dnps": []})
            continue
        dnps = check_game(g["players"], res_map[gid], normalize)
        games.append({"game": gid, "status": FAIL if dnps else PASS, "dnps": dnps})
    return {"games": games,
            "games_checked": sum(g["status"] != UNVERIFIED for g in games),
            "games_failed": sum(g["status"] == FAIL for g in games),
            "games_unverified": [g["game"] for g in games if g["status"] == UNVERIFIED],
            "total_dnps": sum(len(g["dnps"]) for g in games)}


def _load(path: str, key: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("games"), list):
        raise ValueError(f"{path}: expected object with 'games' list")
    for g in data["games"]:
        if not isinstance(g, dict) or "game" not in g or not isinstance(g.get(key), list) \
                or not all(isinstance(x, str) for x in g[key]):
            raise ValueError(f"{path}: each game needs 'game' and string list {key!r}")
    return data


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Sports DNP check (local files only)")
    ap.add_argument("--filing", required=True)
    ap.add_argument("--results", required=True)
    ap.add_argument("--normalize", action="store_true")
    ap.add_argument("--json-out")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    try:
        filing = _load(args.filing, "players")
        results = _load(args.results, "played")
    except (OSError, ValueError) as e:
        print(f"error: bad input: {e}", file=sys.stderr)
        return 2
    summary = check_all(filing, results, args.normalize)
    for g in summary["games"]:
        extra = f" DNP: {', '.join(g['dnps'])}" if g["dnps"] else ""
        print(f"{g['status']:<10} {g['game']}{extra}")
    print(f"games checked: {summary['games_checked']}  games failed: "
          f"{summary['games_failed']}  total DNPs: {summary['total_dnps']}")
    if summary["games_unverified"]:
        print("UNVERIFIED: " + ", ".join(summary["games_unverified"]))
    if args.json_out:
        try:
            Path(args.json_out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        except OSError as e:
            print(f"error: cannot write json-out: {e}", file=sys.stderr)
            return 2
    return 1 if summary["games_failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
