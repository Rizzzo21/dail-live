"""Santa CSV replay: replay submitted programs against puzzles (house semantics).

Usage:
    python scripts/verify/santa_replay.py <submission_csv> [puzzles_csv] [--json-out out.json]

Puzzle CSV: id, starting_values (JSON list), targets (JSON list), value_limit, registers.
Submission CSV: id, program (JSON list of [op, i, j, d], op in + - * /).
A target counts if its value is EVER held in any register. Local files only.

Exit codes: 0 = all replay OK and all ids known, 1 = any failure, 2 = usage/input error.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

DEFAULT_REGISTERS = 48


def replay(S, T, limit, program, registers=DEFAULT_REGISTERS) -> tuple[bool, str]:
    """Return (ok, reason). Mirrors santa_solver.replay."""
    regs: dict[int, int] = dict(enumerate(S))
    seen = set(S)
    if not isinstance(program, list):
        return False, "program is not a list"
    for k, ins in enumerate(program):
        if not isinstance(ins, (list, tuple)) or len(ins) != 4:
            return False, f"instruction {k}: not a 4-tuple"
        op, i, j, d = ins
        if op not in ("+", "-", "*", "/"):
            return False, f"instruction {k}: bad op {op!r}"
        for r in (i, j, d):
            if not isinstance(r, int) or isinstance(r, bool) or not (0 <= r < registers):
                return False, f"instruction {k}: register {r!r} out of range 0..{registers - 1}"
        if i not in regs or j not in regs:
            return False, f"instruction {k}: source register empty"
        a, b = regs[i], regs[j]
        if op == "+":
            v = a + b
        elif op == "-":
            if not a > b:
                return False, f"instruction {k}: subtraction {a}-{b} not positive"
            v = a - b
        elif op == "*":
            v = a * b
        else:
            if b == 0 or a % b != 0:
                return False, f"instruction {k}: inexact division {a}/{b}"
            v = a // b
        if not (0 < v <= limit):
            return False, f"instruction {k}: value {v} outside (0, {limit}]"
        regs[d] = v
        seen.add(v)
    missing = [t for t in T if t not in seen]
    if missing:
        return False, f"missing targets: {missing[:5]}"
    return True, "ok"


def load_puzzles(path: Path) -> dict:
    out = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reg = row.get("registers")
            out[row["id"]] = {
                "S": json.loads(row["starting_values"]),
                "T": json.loads(row["targets"]),
                "limit": int(row["value_limit"]),
                "registers": int(reg) if reg else DEFAULT_REGISTERS,
            }
    return out


def replay_submission(puzzles: dict, subs: list[tuple[str, str]]) -> dict:
    """subs: list of (id, program_json_text)."""
    rows = []
    for pid, prog_text in subs:
        try:
            prog = json.loads(prog_text)
        except ValueError:
            rows.append({"id": pid, "n": 0, "ok": False, "reason": "program is not valid JSON"})
            continue
        n = len(prog) if isinstance(prog, list) else 0
        p = puzzles.get(pid)
        if p is None:
            rows.append({"id": pid, "n": n, "ok": False, "reason": "unknown puzzle id"})
            continue
        ok, reason = replay(p["S"], p["T"], p["limit"], prog, p["registers"])
        rows.append({"id": pid, "n": n, "ok": ok, "reason": reason})
    return {"rows": rows, "total_emitted": sum(r["n"] for r in rows),
            "replay_all_ok": bool(rows) and all(r["ok"] for r in rows)}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Santa CSV replay (local files only)")
    ap.add_argument("submission")
    ap.add_argument("puzzles", nargs="?", default="puzzles.csv")
    ap.add_argument("--json-out")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    try:
        puzzles = load_puzzles(Path(args.puzzles))
        with open(args.submission, newline="", encoding="utf-8") as f:
            subs = [(r["id"], r["program"]) for r in csv.DictReader(f)]
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as e:
        print(f"error: bad input: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    summary = replay_submission(puzzles, subs)
    for r in summary["rows"]:
        print(f"{r['id']}\tn={r['n']}\t{'OK' if r['ok'] else 'FAIL'}\t{r['reason']}")
    print(f"TOTAL emitted: {summary['total_emitted']}")
    print(f"replay_all_ok: {summary['replay_all_ok']}")
    if args.json_out:
        try:
            Path(args.json_out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        except OSError as e:
            print(f"error: cannot write json-out: {e}", file=sys.stderr)
            return 2
    return 0 if summary["replay_all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
