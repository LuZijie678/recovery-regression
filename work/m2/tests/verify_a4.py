"""Compare two verify_b_phase2 runs (pre-A4 and A4) with identical inputs."""
from collections import Counter
from pathlib import Path
import argparse
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solver.contracts import load_json_auto, sha256_json, validate_test_goals
from solver.joint_solver import compute_summary

INPUTS = ("versions", "bounds", "model_sha256", "runtime_states_sha256",
          "m1_analysis_sha256", "paths_sha256")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def verify_run(root, name, history):
    folder = root / name
    doc = load_json_auto(folder / "verified_goals.json")
    ps = load_json_auto(folder / "path_summaries.generated.json")
    require(sha256_json(ps) == history["paths_sha256"] == doc["path_summaries_sha256"],
            f"{name}: path digest mismatch")
    for key in ("bounds", "model_sha256", "runtime_states_sha256", "m1_analysis_sha256"):
        require(history[key] == ps[key], f"{name}: mismatched {key}")
    errors = validate_test_goals(doc)
    require(not errors, errors[:3])
    summary = compute_summary(doc["goals"])
    for k, v in doc["summary"].items():
        require(summary[k] == v == history["summary"][k], f"{name}: inconsistent {k}")
    require(summary["fallback_enum_count"] == 0, "fallback must be disabled")
    sat = [g for g in doc["goals"] if g["solver_status"] == "SAT"]
    plans = {}
    for g in sat:
        key = sha256_json([g[k] for k in ("shared_inputs", "setup_hints", "injection_point",
                                        "fault_plan", "observed_difference")])
        plans.setdefault(key, []).append(g["goal_id"])
    require(plans and plans == {p["key"]: p["goals"] for p in history["plans"]},
            f"{name}: SAT plan mismatch")
    for p in history["plans"]:
        g = p["representative"]
        require(g in sat and g["goal_id"] in plans[p["key"]], f"{name}: wrong representative")
        v = g["verification"]
        actual = [len(p["trace"][side]["requests"]) for side in ("old", "new")]
        expected = [1, 2] if name == "introduce" else [2, 1]
        require(v["executed"] and v["old_injection_activated"] and v["new_injection_activated"]
                and v["observed_diff_matched"] and actual == expected, f"{name}: replay mismatch")
    return doc


def compare(before, after, name):
    old, new = [load_json_auto(root / "phase2.json")["histories"][name] for root in (before, after)]
    for key in INPUTS:
        require(old[key] == new[key], f"{name}: inputs differ at {key}")
    left, right = verify_run(before, name, old), verify_run(after, name, new)
    for key in ("bounds", "path_summaries_sha256", "runtime_states_sha256"):
        require(left[key] == right[key], f"{name}: solver input differs at {key}")
    require("pairing" not in left and "pairing" in right, "expected pre-A4 and A4 batches")
    # Replay timings and traces are checked independently. Compare every original
    # solver field, including goal order, both path IDs, cutoffs, plan and direction.
    reasons, examples, sat = Counter(), {}, []
    for x, y in zip(left["goals"], right["goals"], strict=True):
        x.pop("verification", None)
        y.pop("verification", None)
        reason = y.pop("no_correspondence_reason", None)
        require(x == y, f"{name}: changed goal {x['goal_id']}")
        if y.get("no_correspondence"):
            require(reason, f"{name}: missing reason for {y['goal_id']}")
            ids = (y["old_path_id"], y["new_path_id"], reason)
            reasons[ids] += 1
            examples.setdefault(reason, {k: y[k] for k in ("goal_id", "old_path_id", "new_path_id")})
        if y["solver_status"] == "SAT":
            sat.append({k: y[k] for k in ("goal_id", "old_path_id", "new_path_id")})
    digest = sha256_json(left["goals"])
    require(digest == sha256_json(right["goals"]), f"{name}: serialized goal data changed")
    recorded = Counter((d["old_path_id"], d["new_path_id"], d["reason"])
                       for d in right["diagnostics"]
                       if d["code"] == "NO_CORRESPONDENCE" and "upstream" not in d)
    require(reasons == recorded, f"{name}: diagnostics lost provenance")
    p = right["pairing"]
    require(p["path_pairs"] == p["same_effect_pairs"] + p["single_side_infeasible_pairs"]
            + sum(reasons.values()) + p["aligned_pairs"], f"{name}: unaccounted pair")
    require(p["solver_runs"] + p["solver_cache_hits"] == p["aligned_pairs"]
            and p["solver_cache_hits"] > 0 and p["effect_comparisons"] < p["path_pairs"],
            f"{name}: expected work reduction")
    plans = []
    for a, b in zip(old["plans"], new["plans"], strict=True):
        require(a["key"] == b["key"] and a["goals"] == b["goals"], f"{name}: plan changed")
        rep = b["representative"]
        plans.append(dict(key=b["key"], goals=b["goals"], executed=rep["goal_id"],
                          point=rep["injection_point"], fault_plan=rep["fault_plan"],
                          before=a["representative"]["verification"]["comparison"],
                          after=rep["verification"]["comparison"], trace=b["trace"]))
    return dict(inputs={k: new[k] for k in INPUTS}, pairing=p, summary=right["summary"],
                verified_goal_count=len(right["goals"]), common_goals_sha256=digest,
                examples=examples, sat_paths=sat, plans=plans)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--before", "--after", "--out"):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    result = {name: compare(args.before, args.after, name) for name in ("introduce", "fix")}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    for name, r in result.items():
        print(name, r["verified_goal_count"], "goals unchanged", r["pairing"])


if __name__ == "__main__":
    main()
