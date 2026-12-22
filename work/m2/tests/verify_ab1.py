"""Rebuild AB1 release evidence with paired fixtures and a live Harness.

Run from the repository root after building the Harness. Hand-written controls
are kept outside the solver batch so they never enter SAT statistics.
"""

import argparse
import sys
import tempfile
from pathlib import Path

M2 = Path(__file__).resolve().parents[1]
if str(M2) not in sys.path:
    sys.path.insert(0, str(M2))

import solve_paths
from solver.contracts import (
    dump_json, load_json_auto, sha256_file, validate_observed_difference, validate_test_goals,
)
from solver.harness_verifier import backfill_verifications, verify_goal_on_harness
from solver.state_capture import VERSION_CONFIGS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    fixtures = M2 / "fixtures"
    with tempfile.TemporaryDirectory() as tmp:
        goals_file = Path(tmp) / "goals.json"
        rc = solve_paths.main([
            "--path-summaries", str(fixtures / "path_summaries_min.json"),
            "--runtime-states", str(fixtures / "runtime_states_min.json"),
            "--no-fallback-enum", "--out", str(goals_file),
        ])
        if rc:
            return rc
        doc = load_json_auto(goals_file)

    cases = {"old_c1_no_retry": "C1", "old_408_no_retry": "C3", "old_407_proxy_auth": "C4"}
    sat = [g for g in doc["goals"] if g["solver_status"] == "SAT"]
    if len(sat) != len(cases) or {g["old_path_id"] for g in sat} != set(cases):
        raise ValueError("Expected the C1, C3 and C4 fixture goals")
    results = {}
    for goal in sat:
        case = cases[goal["old_path_id"]]
        results[goal["goal_id"]] = verify_goal_on_harness(goal, case, "2.7.5", "3.2.0")
    backfill_verifications(doc, results)
    errors = validate_test_goals(doc)
    if errors:
        raise ValueError(errors)
    c1 = next(g for g in sat if g["old_path_id"] == "old_c1_no_retry")

    controls = []

    def control(name, case, old, new, changes, expected, invalid_field=None):
        # Each control declares its own expectation. Do not reuse a SAT goal ID.
        od = {**c1["observed_difference"], **changes, "description": name}
        goal = {
            "goal_id": name, "observed_difference": od,
            "injection_point": c1["injection_point"], "fault_plan": c1["fault_plan"],
        }
        if case == "C2":
            goal["injection_point"] = {"logical": "L1", "attempt": 1, "boundary": "during_connect"}
            goal["fault_plan"] = {"fault_type": "close_connection", "max_activations": 1}
        issues = validate_observed_difference(goal)
        # Deliberately send malformed predictions to exercise the independent replay guard.
        v = verify_goal_on_harness(goal, case, old, new)
        passed = (
            v["injection_activated"] and v["observed_diff_matched"] == (expected is None)
            and v["failure_reason"] == expected
            and v["no_observable_diff"] == (case == "C2")
            and (not issues if invalid_field is None else any(invalid_field in e for e in issues))
        )
        controls.append({"goal": goal, "expected_failure_reason": expected,
                         "validation_errors": issues, "verification": v, "passed": passed})

    control("C1_fix", "C1", "3.2.0", "3.3.0", {"old_value": 2, "new_value": 1}, None)
    control("C1_reverse", "C1", "3.2.0", "3.3.0", {}, "DIRECTION_MISMATCH")
    control("C2_no_difference", "C2", "2.7.5", "3.2.0", {}, "MODEL_MISMATCH")
    for field, bad in (("target", "authenticator"), ("unit", "authenticator_sequence"), ("logical", "L2")):
        control("C1_wrong_" + field, "C1", "2.7.5", "3.2.0", {field: bad}, "MODEL_MISMATCH", field)

    passed = (
        doc["summary"]["sat_executed_count"] == len(cases)
        and doc["summary"]["sat_execution_failed_count"] == 0
        and all(c["passed"] for c in controls)
    )
    dump_json(args.out, {
        "passed": passed,
        "inputs": {"source": "MOCK_FIXTURE", "runtime_states": "work/m2/fixtures/runtime_states_min.json",
                   "path_summaries": "work/m2/fixtures/path_summaries_min.json"},
        "release_jar_sha256": {v: sha256_file(VERSION_CONFIGS[v]["jar"])
                               for v in ("2.7.5", "3.2.0", "3.3.0")},
        "test_goals": doc,
        "manual_controls": controls,
    })
    print(f"AB1: {len(results)} fixture goals, {len(controls)} controls, passed={passed}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
