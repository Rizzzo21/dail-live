"""Tests for scripts/verify/rh_audit.py (synthetic fixtures only, no network)."""
import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "rh_audit", Path(__file__).resolve().parent.parent / "scripts" / "verify" / "rh_audit.py")
rh = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rh)


def make_tree(tmp_path):
    tree = tmp_path / "tree"
    (tree / "src").mkdir(parents=True)
    (tree / "src" / "Main.lean").write_text("import X\ntheorem rh : True := trivial\n")
    (tree / "src" / "Aux.lean").write_text("def a := 1\n")
    return tree


def run(tmp_path, tree, manifest, extra=()):
    mp = tmp_path / "m.json"
    mp.write_text(json.dumps(manifest))
    return rh.main(["--tree", str(tree), "--manifest", str(mp), *extra])


def test_all_pass(tmp_path, capsys):
    tree = make_tree(tmp_path)
    out = tmp_path / "out.json"
    m = {"files": ["src/Main.lean"],
         "citations": [{"file": "src/Main.lean", "line": 2, "contains": "theorem rh"}],
         "zero_hits": [{"pattern": r"\bsorry\b", "scope": ["src/*.lean"], "label": "no sorry"}]}
    assert run(tmp_path, tree, m, ["--json-out", str(out)]) == 0
    assert json.loads(out.read_text())["verdict"] == "pass"
    assert "PASS" in capsys.readouterr().out


def test_missing_file_fails(tmp_path):
    tree = make_tree(tmp_path)
    assert run(tmp_path, tree, {"files": ["src/Nope.lean"]}) == 1


def test_citation_wrong_content_fails(tmp_path):
    tree = make_tree(tmp_path)
    m = {"citations": [{"file": "src/Main.lean", "line": 1, "contains": "theorem rh"}]}
    assert run(tmp_path, tree, m) == 1


def test_citation_out_of_range_fails(tmp_path):
    tree = make_tree(tmp_path)
    for line in (0, 99):
        r = rh.check_citation(tree, {"file": "src/Main.lean", "line": line, "contains": "x"})
        assert r["status"] == "FAIL" and "out of range" in r["detail"]


def test_zero_hits_reports_count(tmp_path):
    tree = make_tree(tmp_path)
    (tree / "src" / "Aux.lean").write_text("def a := sorry\n")
    r = rh.check_zero_hits(tree, {"pattern": "sorry", "scope": ["src/*.lean"], "label": "s"})
    assert r["status"] == "FAIL" and r["hits"] == 1
    assert run(tmp_path, tree, {"zero_hits": [
        {"pattern": "sorry", "scope": ["src/*.lean"], "label": "s"}]}) == 1


def test_repo_match_mismatch_absent(tmp_path):
    tree = make_tree(tmp_path)
    want = {"repo": {"owner": "acme", "tag": "v1"}}
    # absent -> UNVERIFIED, overall pass
    s = rh.run_checks(tree, want)
    assert s["results"][0]["status"] == "UNVERIFIED" and s["verdict"] == "pass"
    assert run(tmp_path, tree, want) == 0
    (tree / "repo.json").write_text(json.dumps({"owner": "acme", "tag": "v1"}))
    assert rh.run_checks(tree, want)["results"][0]["status"] == "PASS"
    (tree / "repo.json").write_text(json.dumps({"owner": "evil", "tag": "v1"}))
    assert run(tmp_path, tree, want) == 1


def test_bad_inputs_exit_2(tmp_path):
    tree = make_tree(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert rh.main(["--tree", str(tree), "--manifest", str(bad)]) == 2
    assert rh.main(["--tree", str(tree), "--manifest", str(tmp_path / "none.json")]) == 2
    good = tmp_path / "g.json"
    good.write_text("{}")
    assert rh.main(["--tree", str(tmp_path / "no_tree"), "--manifest", str(good)]) == 2
    assert rh.main([]) == 2
