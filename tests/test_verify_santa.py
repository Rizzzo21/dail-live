"""Tests for scripts/verify/santa_replay.py (synthetic fixtures only, no network)."""
import csv
import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "santa_replay",
    Path(__file__).resolve().parent.parent / "scripts" / "verify" / "santa_replay.py")
sr = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sr)


def test_valid_program():
    # S=[2,3]: r2 = 2+3 = 5; r3 = 5*3 = 15. Targets 5 and 15 both seen.
    ok, why = sr.replay([2, 3], [5, 15], 100, [["+", 0, 1, 2], ["*", 2, 1, 3]])
    assert ok, why


def test_division_inexact_and_zero_divisor():
    ok, why = sr.replay([7, 2], [3], 100, [["/", 0, 1, 2]])
    assert not ok and "division" in why  # 7 % 2 != 0
    ok, _ = sr.replay([6, 3], [2], 100, [["/", 0, 1, 2]])
    assert ok  # 6/3 = 2 exact


def test_subtraction_non_positive():
    assert not sr.replay([3, 3], [1], 100, [["-", 0, 1, 2]])[0]  # 0 not allowed
    assert not sr.replay([2, 5], [1], 100, [["-", 0, 1, 2]])[0]  # negative
    assert sr.replay([5, 2], [3], 100, [["-", 0, 1, 2]])[0]


def test_value_over_limit():
    ok, why = sr.replay([10, 11], [21], 20, [["+", 0, 1, 2]])
    assert not ok and "outside" in why
    assert sr.replay([10, 10], [20], 20, [["+", 0, 1, 2]])[0]  # limit inclusive


def test_missing_target():
    ok, why = sr.replay([2, 3], [5, 99], 100, [["+", 0, 1, 2]])
    assert not ok and "[99]" in why


def test_target_in_starting_values_counts():
    assert sr.replay([2, 3], [3], 100, [])[0]


def test_ever_held_even_if_overwritten():
    # 5 stored to r0 then overwritten by 5+3=8 into r0; 5 was held at some point.
    prog = [["+", 0, 1, 0], ["+", 0, 1, 0]]
    assert sr.replay([2, 3], [5, 8], 100, prog)[0]


def test_bad_instructions():
    assert not sr.replay([2, 3], [5], 100, [["+", 0, 1]])[0]
    assert not sr.replay([2, 3], [5], 100, [["%", 0, 1, 2]])[0]
    assert not sr.replay([2, 3], [5], 100, [["+", 0, 5, 2]])[0]  # empty source
    assert not sr.replay([2, 3], [5], 100, [["+", 0, 1, 48]])[0]  # dest out of range
    assert not sr.replay([2, 3], [5], 100, [["+", 0, 1, 4]], registers=4)[0]


def write_csvs(tmp_path, sub_rows):
    pz = tmp_path / "puzzles.csv"
    with open(pz, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "starting_values", "targets", "value_limit", "registers"])
        w.writerow(["p1", "[2,3]", "[5,15]", 100, 48])
    sb = tmp_path / "sub.csv"
    with open(sb, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "program"])
        for r in sub_rows:
            w.writerow(r)
    return sb, pz


GOOD = json.dumps([["+", 0, 1, 2], ["*", 2, 1, 3]])


def test_cli_ok(tmp_path, capsys):
    sb, pz = write_csvs(tmp_path, [["p1", GOOD]])
    out = tmp_path / "o.json"
    assert sr.main([str(sb), str(pz), "--json-out", str(out)]) == 0
    s = json.loads(out.read_text())
    assert s["replay_all_ok"] and s["total_emitted"] == 2
    assert "TOTAL emitted: 2" in capsys.readouterr().out


def test_unknown_puzzle_id_fails(tmp_path):
    sb, pz = write_csvs(tmp_path, [["p1", GOOD], ["zzz", GOOD]])
    assert sr.main([str(sb), str(pz)]) == 1


def test_bad_input_exit_2(tmp_path):
    sb, pz = write_csvs(tmp_path, [["p1", GOOD]])
    assert sr.main([str(sb), str(tmp_path / "missing.csv")]) == 2
    assert sr.main([str(tmp_path / "missing.csv"), str(pz)]) == 2
    assert sr.main([]) == 2


def test_bad_program_json_fails_row(tmp_path):
    sb, pz = write_csvs(tmp_path, [["p1", "not json"]])
    assert sr.main([str(sb), str(pz)]) == 1
