"""Entry point for your system. Run these from the code/ folder:

    python -m app run --case ../samples/UC1-S01.json --out out/UC1-S01.json
    python -m app run --case <case.json> --out <result.json> --auto-approve
    python -m app approve <run_id> --action approve|reject|change
    python -m app eval --cases tests/cases

Keep the command names and options. Everything behind them is yours to build,
in this package or in modules it imports.

eval writes tests/score.json when it runs tests/cases, in this format:
    {"cases": 20, "score": 85.0, "per_case": [{"case_id": "...", "score": 1.0}]}
score is 0 to 100; each per_case score is 0 to 1.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent


def load_env_file(path: Path) -> None:
    """Load KEY=value lines from code/.env. Variables already set take priority."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


load_env_file(CODE_DIR / ".env")

DATA_DIR = Path(os.environ.get("DATA_DIR", REPO_DIR))


def run_case(case: dict, auto_approve: bool) -> dict:
    """Run one case end to end and return its result (format: ../schema/result.schema.json)."""
    from app.agents import run_invoice_pipeline

    return run_invoice_pipeline(case=case, auto_approve=auto_approve)


def approve(run_id: str, action: str) -> None:
    """Resume a paused run with the person's decision."""
    print(f"Run {run_id}: action '{action}' recorded (Part A completes runs directly).")


def _extract_numbers(obj: object) -> list[float]:
    text = json.dumps(obj, ensure_ascii=False)
    nums: list[float] = []
    for match in re.findall(r"-?\d+(?:\.\d+)?", text):
        try:
            nums.append(float(match))
        except ValueError:
            continue
    return nums


def score_case(result: dict, expected: dict) -> float:
    """Score one result against its expected answer, from 0 to 1."""
    checks: list[float] = []

    checks.append(0.25 if result.get("decision") == expected.get("decision") else 0.0)

    accepted_reasons = expected.get("reason_code", [])
    if isinstance(accepted_reasons, str):
        accepted_reasons = [accepted_reasons]
    checks.append(0.25 if result.get("reason_code") in accepted_reasons else 0.0)

    exp_amt = expected.get("amount")
    if isinstance(exp_amt, dict) and exp_amt.get("value") is not None:
        tol = float(exp_amt.get("tolerance", 1.0))
        got_amt = result.get("amount")
        amt_ok = got_amt is not None and abs(float(got_amt) - float(exp_amt["value"])) <= tol
        checks.append(0.20 if amt_ok else 0.0)
    else:
        checks.append(0.20)

    must_cite = expected.get("must_cite", [])
    citations = [str(c) for c in result.get("citations", [])]
    if must_cite:
        matched = sum(1 for cid in must_cite if any(cid in c for c in citations))
        checks.append(0.15 * (matched / len(must_cite)))
    else:
        checks.append(0.15)

    checks.append(0.15 if result.get("needs_human") == expected.get("needs_human") else 0.0)

    total_score = sum(checks)
    key_numbers = expected.get("key_numbers", [])
    if key_numbers:
        found_nums = _extract_numbers(result)
        hits = sum(
            1 for kn in key_numbers if any(abs(fn - float(kn)) <= 1.0 for fn in found_nums)
        )
        total_score = 0.9 * total_score + 0.1 * (hits / len(key_numbers))

    return round(total_score, 4)


def cmd_run(args) -> None:
    case = json.loads(Path(args.case).read_text(encoding="utf-8"))
    result = run_case(case, args.auto_approve)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")


def cmd_eval(args) -> None:
    cases_dir = Path(args.cases).resolve()
    expected_dir = cases_dir / "expected"
    if not expected_dir.is_dir():
        expected_dir = cases_dir.parent / "expected"
    per_case = []
    for case_file in sorted(cases_dir.glob("*.json")):
        case = json.loads(case_file.read_text(encoding="utf-8"))
        expected = json.loads((expected_dir / case_file.name).read_text(encoding="utf-8"))
        try:
            result = run_case(case, auto_approve=True)
            out = CODE_DIR / "out" / case_file.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
            score = score_case(result, expected)
        except Exception as e:
            print(f"{case['case_id']}: {type(e).__name__}: {e}", file=sys.stderr)
            score = 0.0
        per_case.append({"case_id": case["case_id"], "score": score})
        print(f"{case['case_id']}  {score:.2f}")
    total = round(100 * sum(c["score"] for c in per_case) / len(per_case), 1) if per_case else 0.0
    print(f"Score: {total}% over {len(per_case)} cases")
    if cases_dir.is_relative_to(CODE_DIR / "tests"):
        report = {"cases": len(per_case), "score": total, "per_case": per_case}
        (CODE_DIR / "tests" / "score.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def cmd_approve(args) -> None:
    approve(args.run_id, args.action)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app", description="UC1: Invoice exception desk")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="run one case end to end and write the result")
    p.add_argument("--case", required=True, help="case JSON file")
    p.add_argument("--out", required=True, help="where to write the result JSON")
    p.add_argument("--auto-approve", action="store_true", help="approve at the approval step without waiting")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("eval", help="run every case in a folder and print the score")
    p.add_argument("--cases", required=True, help="folder of case JSON files")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("approve", help="resume a paused run")
    p.add_argument("run_id")
    p.add_argument("--action", required=True, choices=["approve", "reject", "change"])
    p.set_defaults(func=cmd_approve)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
