"""Tests for scripts/verify/sports_dnp.py (synthetic fixtures only, no network)."""
import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "sports_dnp",
    Path(__file__).resolve().parent.parent / "scripts" / "verify" / "sports_dnp.py")
sd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sd)


def run(tmp_path, filing, results, extra=()):
    f, r = tmp_path / "f.json", tmp_path / "r.json"
    f.write_text(json.dumps(filing))
    r.write_text(json.dumps(results))
    return sd.main(["--filing", str(f), "--results", str(r), *extra])


def test_all_played_passes(tmp_path):
    f = {"games": [{"game": "g1", "players": ["A B", "C D"]}]}
    r = {"games": [{"game": "g1", "played": ["C D", "A B", "E F"]}]}
    assert run(tmp_path, f, r) == 0


def test_one_dnp_fails_only_that_game():
    f = {"games": [{"game": "g1", "players": ["A", "B"]}, {"game": "g2", "players": ["C"]}]}
    r = {"games": [{"game": "g1", "played": ["A"]}, {"game": "g2", "played": ["C"]}]}
    s = sd.check_all(f, r)
    assert [g["status"] for g in s["games"]] == ["FAIL", "PASS"]
    assert s["games"][0]["dnps"] == ["B"]
    assert s["games_failed"] == 1 and s["total_dnps"] == 1 and s["games_checked"] == 2


def test_dnp_exit_1(tmp_path):
    f = {"games": [{"game": "g1", "players": ["A", "B"]}]}
    r = {"games": [{"game": "g1", "played": ["A"]}]}
    assert run(tmp_path, f, r) == 1


def test_missing_game_unverified_not_failing(tmp_path):
    f = {"games": [{"game": "g1", "players": ["A"]}, {"game": "g2", "players": ["B"]}]}
    r = {"games": [{"game": "g1", "played": ["A"]}]}
    s = sd.check_all(f, r)
    assert s["games"][1]["status"] == "UNVERIFIED"
    assert s["games_unverified"] == ["g2"] and s["games_checked"] == 1
    assert run(tmp_path, f, r) == 0


def test_normalize(tmp_path):
    f = {"games": [{"game": "g1", "players": ["  Jo  Smith "]}]}
    r = {"games": [{"game": "g1", "played": ["jo smith"]}]}
    assert run(tmp_path, f, r) == 1
    assert run(tmp_path, f, r, ["--normalize"]) == 0


def test_strip_without_normalize():
    assert sd.check_game([" A "], ["A"]) == []


def test_empty_players_passes():
    f = {"games": [{"game": "g1", "players": []}]}
    r = {"games": [{"game": "g1", "played": []}]}
    assert sd.check_all(f, r)["games"][0]["status"] == "PASS"


def test_bad_input_exit_2(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[]")
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps({"games": []}))
    assert sd.main(["--filing", str(bad), "--results", str(ok)]) == 2
    assert sd.main(["--filing", str(tmp_path / "x.json"), "--results", str(ok)]) == 2
    assert sd.main([]) == 2
