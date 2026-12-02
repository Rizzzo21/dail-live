# scripts/verify — adjudication harnesses

Three stdlib-only Python 3.12 checkers. **None of them fetch from the network or
live scores.** All inputs are files passed as arguments.

Exit codes (all three): `0` pass (UNVERIFIED allowed), `1` any FAIL, `2` usage/input error.

## rh_audit.py — RH audit checker

```
python scripts/verify/rh_audit.py --tree <dir> --manifest manifest.json [--json-out out.json]
```

Checks a manifest against a local tree only. Each check prints PASS/FAIL/UNVERIFIED.
`repo` is verified only from `<tree>/repo.json` (`{"owner":..., "tag":...}`); if that file is
absent the result is UNVERIFIED (neither pass nor fail). `.git/config` and remotes are never read.

```json
{
  "files": ["Main.lean"],
  "citations": [{"file": "Main.lean", "line": 3, "contains": "theorem rh"}],
  "zero_hits": [{"pattern": "\\bsorry\\b", "scope": ["**/*.lean"], "label": "no sorry"}],
  "repo": {"owner": "acme", "tag": "v1.0"}
}
```

## santa_replay.py — Santa CSV replay

```
python scripts/verify/santa_replay.py submission.csv [puzzles.csv] [--json-out out.json]
```

Puzzles CSV: `id,starting_values,targets,value_limit,registers` (JSON lists for the two list
columns). Submission CSV: `id,program` (JSON list of `[op,i,j,d]`, op in `+ - * /`).
Semantics match `santa_solver.replay`: registers start with the starting values, `-` needs
a>b, `/` needs exact non-zero divisor, every result in `(0, value_limit]`, and a target counts
if its value is ever held. Unknown submission ids are reported per-row and fail the run.

```
id,starting_values,targets,value_limit,registers
p1,"[2,3]","[5,15]",100,48
```
```
id,program
p1,"[[""+"",0,1,2],[""*"",2,1,3]]"
```

## sports_dnp.py — post-game named-player check

```
python scripts/verify/sports_dnp.py --filing filing.json --results results.json [--normalize] [--json-out out.json]
```

A game FAILS if any named player is absent from `played` (DNP). A game with no entry in the
results is UNVERIFIED. Names match exactly after stripping whitespace; `--normalize` also
lowercases and collapses internal whitespace.

```json
{"games": [{"game": "g1", "players": ["A Smith", "B Jones"]}]}
```
```json
{"games": [{"game": "g1", "played": ["A Smith"]}]}
```
