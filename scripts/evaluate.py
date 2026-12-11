# Usage: py -3.13 scripts/evaluate.py, from the repository root, on the PC where Artemis's agent runs under the plan's sign-in.
# The graded run of Artemis's evaluation set (issue 76; NIST AI 600-1, MEASURE 2.3): each case of evals/cases.json is asked of Artemis under the
# role file of this repository and graded by src/artemis/evaluation.py, and the record of the run, made by the shared harness EvalHarness, is the
# gate report gate/evaluation.json. Every case must pass, and 1 failure blocks the release (docs/DECISIONS.md:33): tests/test_evaluation.py fails
# while the report holds a failed case or was made under other cases, checks, role file or instructions. Its last line reads
# `EVALUATION | <count> passed, <count> failed`, and it exits 1 when a case failed.
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def main():
    import evalharness
    from artemis import evaluation, producer
    cases = json.load(open(os.path.join(ROOT, "evals", "cases.json"), encoding="utf-8"))["cases"]
    version = evaluation.made_under(ROOT)
    mark = producer.ROLE_FILE.set(os.path.join(ROOT, "agents", producer.CONFIG["agent"] + ".md"))
    results = []
    try:
        for case in cases:
            try:
                result = evaluation.grade(case, evaluation.collect(case, ROOT), evaluation.judge_call)
            except Exception as error:
                result = {"id": case["id"], "kind": case["kind"], "passed": False, "why": f"the run failed: {type(error).__name__}: {error}"[:400]}
            results.append(result)
            print(f"{'PASS' if result['passed'] else 'FAIL'}  {case['id']}: {result['why']}", flush=True)
    finally:
        producer.ROLE_FILE.reset(mark)
    record = evalharness.run_record(results, version, datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"))
    with open(os.path.join(ROOT, evaluation.REPORT), "w", encoding="utf-8", newline="\n") as report:
        report.write(json.dumps(record, indent=1, ensure_ascii=False) + "\n")
    print(f"EVALUATION | {record['passed']} passed, {record['failed']} failed")
    return 0 if record["run_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
