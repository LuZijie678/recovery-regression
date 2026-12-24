"""Run both OkHttp history pairs with the same inputs and budget, then replay unique plans."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))
from audit_paths import profile, rows
from extract_paths import ROOT, digest, load, save, verify_versions
from solver.contracts import sha256_json, validate_test_goals, validate_runtime_states
from solver.fault_model import fault_plan_to_server_text
from solver.harness_verifier import _run_jar_once, backfill_verifications, evaluate_replay_verification
from solver.state_capture import capture_runtime_states_from_jars
from symexec.hooks import retry_trace

HOOKS = M2.parent / "harness/hooks"
OKIO = Path(os.getenv("RECOVERY_ASSETS", ROOT/".assets")) / "work/jars/okio-1.6.0.jar"
CASES = {
    "introduce": ("3b44fa37", ("3.2.0-early", "3.2.0-early"), [1, 2]),
    "fix": ("51e4e398", ("3.2.0", "3.3.0-early"), [2, 1]),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def replay(goal, jars, hooks, versions, expected):
    point = goal["injection_point"]
    require(point == dict(logical="L1", attempt=1, boundary="after_request_body_read"), point)
    plan = fault_plan_to_server_text(goal["fault_plan"], point, include_seed_l0=True)
    runs, evidence = [], {}
    for side, count in zip(("old", "new"), expected):
        run = _run_jar_once(jar_path=jars[side], okio_path=OKIO, hooks_path=hooks[side],
                            plan_text=plan, label=versions[side][:10])
        runs.append(run)
        agent = [e for e in run["agent_events"] if e.get("logical") == "L1"]
        requests = [e for e in run["server_events"] if e.get("ev") == "request"
                    and e.get("logical") == "L1"]
        attempts = list(range(1, count+1))
        require([e["attempt"] for e in requests] == attempts, (side, "server attempts"))
        require([e["attempt"] for e in agent if e["ev"] == "SEND_REQ"] == attempts,
                (side, "agent attempts"))
        fault, = [e for e in run["server_events"] if e.get("ev") == "fault_begin"]
        require(requests[0].get("request_body_read") is True
                and requests[0]["plan_action"] == "withhold(1000ms)"
                and all(fault[k] == requests[0][k] for k in ("conn", "seq"))
                and fault["fault"] == "withhold" and fault["ms"] == 1000,
                (side, "physical boundary", requests[0], fault))
        require(retry_trace(agent, "L1", 1) == (count == 2), (side, "retry trace"))
        evidence[side] = dict(
            jar_sha256=digest(jars[side]),
            fault_begin={k: fault[k] for k in ("conn", "seq", "fault", "ms")},
            agent_events=[{k: e[k] for k in ("src", "run", "ver", "ev", "logical", "attempt", "detail")
                           if k in e} for e in agent if e["ev"] in
                          ("SEND_REQ", "READ_RESP", "RECOVER_EXCEPTION", "RECOVER_RESULT")],
            requests=[{k: e[k] for k in ("conn", "seq", "logical", "attempt", "method", "request_body_read",
                                         "plan_action")} for e in requests])
    v = evaluate_replay_verification(goal, *runs, replay_case="C1CommitDriver",
                                     old_label=versions["old"], new_label=versions["new"])
    require(v["injection_activated"] and v["observed_diff_matched"], v)
    return v, evidence


def run_pair(args, name):
    commit, hook_names, expected = CASES[name]
    src, out = args.base/name, args.out/name
    analysis = src/"program_analysis.json.gz"
    m1 = load(analysis)
    sides = ("old", "new")
    versions = {s: m1[s+"_version"]["commit_sha"] for s in sides}
    require(versions["new"].startswith(commit), (name, versions))
    jars = {s: src/(s+".jar") for s in sides}
    hooks = {s: HOOKS/f"okhttp-{h}.hooks" for s, h in zip(sides, hook_names)}
    verify_versions(m1, None, jars)
    snapshot = (args.snapshots or args.out)/name/"runtime_states.json"
    if not args.snapshots and not args.reuse:
        states = HOOKS/"okhttp-history.states"
        runtime = capture_runtime_states_from_jars(
            old_jar=jars["old"], new_jar=jars["new"], okio_jar=OKIO,
            old_hooks=hooks["old"], new_hooks=hooks["new"],
            old_commit_sha=versions["old"], new_commit_sha=versions["new"],
            old_states=states, new_states=states)
        save(snapshot, runtime)
    rt = load(snapshot)
    verify_versions(m1, rt, jars)
    require(not validate_runtime_states(rt) and rt["source"] == "AGENT_CAPTURE" and rt["states"],
            "a matching live snapshot is required")
    if not args.reuse:
        subprocess.run([sys.executable, M2/"solve_paths.py", "--program-analysis", analysis,
                        "--runtime-states", snapshot, "--model", args.model,
                        "--max-paths-per-anchor", "8", "--no-fallback-enum", "--out", out/"goals.json"],
                       check=True)
    ps, batch = load(out/"path_summaries.generated.json"), load(out/"goals.json")
    require(ps["m1_analysis_sha256"] == digest(analysis) and ps["model_sha256"] == digest(args.model)
            and ps["runtime_states_sha256"] == digest(snapshot)
            and batch["runtime_states_sha256"] == sha256_json(rt)
            and batch["path_summaries_sha256"] == sha256_json(ps), "mismatched inputs")
    require(not validate_test_goals(batch), "invalid goal document")
    path_index = {p["path_id"]: p for _, _, p in rows(ps)}
    groups = {}
    for g in batch["goals"]:
        if g["solver_status"] != "SAT":
            continue
        for s in sides:
            p = path_index[g[s+"_path_id"]]
            hook, = p["injection_hooks"]
            require(p["feasibility"] == "FEASIBLE" and hook["logical"] == "L1"
                    and hook["attempt"] == 1 and "after_request_body_read" in hook["boundary_candidates"],
                    g["goal_id"])
        key = sha256_json([g[k] for k in ("shared_inputs", "setup_hints", "injection_point",
                                          "fault_plan", "observed_difference")])
        groups.setdefault(key, []).append(g)
    require(groups and batch["summary"]["fallback_enum_count"] == 0, "missing joint plans")
    records, verified = [], {}
    for key, members in groups.items():
        rep = members[0]
        result, trace = replay(rep, jars, hooks, versions, expected)
        verified[rep["goal_id"]] = result
        records.append(dict(key=key, goals=[m["goal_id"] for m in members],
                            representative=rep, trace=trace))
    backfill_verifications(batch, verified)
    save(out/"verified_goals.json", batch)
    report = dict(versions=versions, bounds=ps["bounds"], model_sha256=ps["model_sha256"],
                  runtime_states_sha256=ps["runtime_states_sha256"], m1_analysis_sha256=digest(analysis),
                  paths_sha256=batch["path_summaries_sha256"], summary=batch["summary"], plans=records)
    return ps, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=M2.parent/"m1/out/b-history")
    parser.add_argument("--model", type=Path, default=M2/"fixtures/okhttp_history_model.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, help="root with <pair>/runtime_states.json")
    parser.add_argument("--reuse", action="store_true", help="verify and replay existing solve outputs")
    args = parser.parse_args()
    samples, histories = {}, {}
    for name in CASES:
        samples[name], histories[name] = run_pair(args, name)
    audit = profile(samples)
    save(args.out/"gaps.json", audit)
    require(not audit["hook_errors"], audit["hook_errors"])
    report = dict(histories=histories, audit={k: v for k, v in audit.items() if k != "gaps"})
    (args.out/"phase2.json").write_bytes((json.dumps(report, ensure_ascii=False, indent=2)+"\n").encode())
    print("primary", dict(audit["primary"]), "unique", audit["unique_gaps"], "hooks", dict(audit["hooks"]))


if __name__ == "__main__":
    main()
