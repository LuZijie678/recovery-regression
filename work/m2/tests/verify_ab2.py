"""AB2. Rebuild mock and live predictions separately, then replay each plan on both JARs."""
import argparse
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))
from audit_paths import profile, rows
from extract_paths import digest, load, save, verify_versions
from hc5.capture import FIXTURE, inputs, require
from hc5.live import build, run, BOUNDARIES, CHALLENGE
from hc5.prepare import VERSIONS, dependencies
from hc5.trace import observe
from solver.contracts import sha256_json, validate_test_goals
from solver.harness_verifier import (backfill_verifications, evaluate_replay_verification,
                                     select_representative_goal_ids)


def solve(base, out):
    ps = out/"path_summaries.generated.json"
    runtime = out/"runtime_states.json"
    cmd = [sys.executable, M2/"extract_paths.py", "--program-analysis", base/"program_analysis.json.gz",
           "--runtime-states", runtime, "--model", out/"model.json", "--max-paths-per-anchor", "8",
           "--out", ps]
    for side in VERSIONS:
        cmd.extend(["--"+side+"-classpath", os.pathsep.join(map(str, dependencies(base, side)))])
    subprocess.run(cmd, check=True)
    subprocess.run([sys.executable, M2/"solve_paths.py", "--path-summaries", ps, "--runtime-states", runtime,
                    "--no-fallback-enum", "--out", out/"goals.json"], check=True)


def check_inputs(base):
    m1 = load(base/"program_analysis.json.gz")
    archived = load(M2.parents[1]/"docs/evidence/m2/cross-library-httpclient5-sat.json")
    verify_versions(m1, None, {s: base/(s+".jar") for s in VERSIONS})
    for side, (_, commit) in VERSIONS.items():
        manifest = load(base/(side+".manifest.json"))
        version = m1[side+"_version"]
        require(version["commit_sha"] == manifest["commit_sha"] == commit and
                manifest["source_tree_sha256"] == version["source_tree_sha256"] ==
                archived[side+"_version"]["source_tree_sha256"] and
                manifest["jar_sha256"] == version["jar_sha256"], "artifact mismatch: "+side)
        for jar in dependencies(base, side):
            require(digest(jar) == manifest["dependency_sha256"][jar.name], "wrong dependency: "+jar.name)
    return m1


def exercise(base, agent, point, plan, *, keep=True):
    require(point["logical"] == "L1" and point["attempt"] == 1 and plan["fault_type"] == "reply_status"
            and plan["max_activations"] == 1, "unsupported fault")
    return {s: run(base, agent, s, plan["status"], point["boundary"], plan.get("headers"), keep)
            for s in VERSIONS}


def batch(base, out, agent, m1, runtime, model, live):
    snapshot = out/"runtime_states.json"
    verify_versions(m1, runtime, {s: base/(s+".jar") for s in VERSIONS})
    save(snapshot, runtime)
    save(out/"model.json", model)
    solve(base, out)
    ps = load(out/"path_summaries.generated.json")
    doc = load(out/"goals.json")
    require(ps["m1_analysis_sha256"] == digest(base/"program_analysis.json.gz") and
            ps["runtime_states_sha256"] == digest(snapshot) and ps["model_sha256"] == digest(out/"model.json")
            and doc["runtime_states_sha256"] == sha256_json(runtime)
            and doc["path_summaries_sha256"] == sha256_json(ps), "solver input mismatch")
    require(not validate_test_goals(doc) and not doc["summary"]["fallback_enum_count"], "invalid solve")
    path_index = {p["path_id"]: (a, p) for _, a, p in rows(ps)}
    audit = profile({"hc5": ps})
    require(not audit["hook_errors"], "invalid injection hooks")
    save(out/"gaps.json", audit.pop("gaps"))
    audit["tunnel_feasible"] = dict(Counter(side for side, a, p in rows(ps)
                                            if "#createTunnelToTarget(" in a["method"]
                                            and p["feasibility"] == "FEASIBLE"))
    require(all(a["exploration_status"] != "FAILED" for side in ps["sides"].values()
                for a in side["anchors"]), "failed Jimple extraction")
    counts = Counter()
    goals = {}
    for g in doc["goals"]:
        if g["solver_status"] != "SAT":
            continue
        require(g["generation_source"] == "JOINT_SMT" and g["observed_difference"]["category"] == "RESOURCE_RELEASE",
                "unexpected SAT category")
        status = g["fault_plan"]["status"]
        require(g["fault_category"] == ("PROTOCOL_CHALLENGE" if status == 407 else "NETWORK_FAULT"),
                "wrong fault category")
        for side in VERSIONS:
            anchor, path = path_index[g[side+"_path_id"]]
            hook, = path["injection_hooks"]
            require("#createTunnelToTarget(" in anchor["method"] and path["feasibility"] == "FEASIBLE"
                    and hook["logical"] == "L1" and hook["attempt"] == 1
                    and g["injection_point"]["boundary"] in hook["boundary_candidates"], "bad path")
            if live:
                status_symbols = [v for v in path["symbols"] if v["role"] == "FAULT_OUTCOME"]
                require(len(status_symbols) == 1 and hook["fault_outcome_symbol"] == status_symbols[0]["name"]
                        and status_symbols[0]["origin"] == "tunnelResponse.code" and not g["shared_inputs"],
                        "response identity or driver mapping")
        key = (status, g["injection_point"]["boundary"])
        counts[key] += 1
        goals[g["goal_id"]] = g
    reps = select_representative_goal_ids(doc["goals"], only_sat=True)
    require(len(reps) == 6 and set(counts) == {(s, b) for s in (407, 408, 503) for b in BOUNDARIES},
            ("missing replay scenario", counts))
    verified, cases, plain = {}, [], {}
    for gid in reps:
        g = goals[gid]
        point, plan = g["injection_point"], g["fault_plan"]
        pair = exercise(base, agent, point, plan)
        save(out/"events"/(gid+".json"), pair)
        v = evaluate_replay_verification(g, pair["old"], pair["new"], replay_case="HC5_CONNECT",
                                         old_label=VERSIONS["old"][0], new_label=VERSIONS["new"][0])
        require(v["injection_activated"] and v["observed_diff_matched"] == live and
                (live or v["failure_reason"] == "MODEL_MISMATCH"), (gid, v))
        verified[gid] = v
        if live and point["boundary"] == BOUNDARIES[0]:
            check = {}
            for side in VERSIONS:
                control = run(base, agent, side, plan["status"], headers=plan.get("headers"), instrument=False)
                require([e["ev"] for e in control["agent_events"]] == ["client", "finished"]
                        and all(control["client"].get(k) == pair[side]["client"].get(k)
                                for k in ("outcome", "reason", "detail")), "Agent changed client result")
                check[side] = control
            save(out/"plain"/(gid+".json"), check)
            plain[str(plan["status"])] = {s: check[s]["client"]["reason"] for s in VERSIONS}
            if plan["status"] == 407:
                save(out.parent/"ab2-sample.json", dict(goal={k: g[k] for k in
                     ("goal_id", "generation_source", "solver_status", "fault_category", "injection_point",
                      "fault_plan", "observed_difference")}, runs=pair))
        cases.append(dict(goal=gid, paths=[g[s+"_path_id"] for s in VERSIONS],
                          boundary=point["boundary"], status=plan["status"], category=g["fault_category"],
                          group_size=counts[plan["status"], point["boundary"]],
                          activated=v["injection_activated"], matched=v["observed_diff_matched"],
                          reason=v["failure_reason"], comparison=v["comparison"]))
    backfill_verifications(doc, verified)
    require(not validate_test_goals(doc) and doc["summary"]["sat_executed_count"] == 6, "backfill failed")
    save(out/"verified_goals.json.gz", doc)
    return dict(source=runtime["source"], snapshot_sha256=digest(snapshot), model_sha256=digest(out/"model.json"),
                without_agent=plain, audit=audit,
                bounds=ps["bounds"], summary=doc["summary"], cases=sorted(cases, key=lambda c: (c["status"], c["boundary"])),
                example={s: verified[reps[0]][s+"_observable"]["resource_trace"] for s in VERSIONS})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    base, out = args.base.resolve(), args.out.resolve()
    m1 = check_inputs(base)
    agent = build(base, out)
    report = dict(versions={s: load(base/(s+".manifest.json")) for s in VERSIONS},
                  m1_status=m1["status"], m1_sha256=digest(base/"program_analysis.json.gz"))
    # Reproduce the old fixture on these builds only after verifying both source trees.
    mock = load(M2/"fixtures/httpclient5_runtime_states.json")
    for side in VERSIONS:
        version = mock[side+"_version"]
        require(version["commit_sha"] == VERSIONS[side][1], "wrong fixture version")
        version["jar_sha256"] = m1[side+"_version"]["jar_sha256"]
    report["mock"] = batch(base, out/"mock", agent, m1, mock, load(FIXTURE), False)
    point = dict(logical="L1", attempt=1, boundary=BOUNDARIES[0])
    seed = dict(fault_type="reply_status", max_activations=1, status=403, headers={})
    seeds = exercise(base, agent, point, seed)
    for r in seeds.values():
        observe(r, point, seed)
    save(out/"seeds.json", seeds)
    runtime, model = inputs(m1, seeds)
    # Isolate the challenge predicate and single-use stream behavior on identical captures.
    initial = load(FIXTURE)["calls"]
    for name in ("captured", "challenge"):
        variant = deepcopy(model)
        for sig, cfg in variant["calls"].items():
            if "stream_op" in cfg or (name == "captured" and "status_equals" in cfg):
                variant["calls"][sig] = initial[sig]
        report[name] = batch(base, out/name, agent, m1, runtime, variant, False)
    report["live"] = batch(base, out/"live", agent, m1, runtime, model, True)
    report["sample_sha256"] = digest(out/"ab2-sample.json")
    require(all(report[k]["bounds"] == report["mock"]["bounds"]
                for k in ("captured", "challenge", "live")), "budget changed")
    require(len({report[k]["snapshot_sha256"] for k in ("captured", "challenge", "live")}) == 1,
            "calibration changed")
    report["bindings"] = {row["side"]: len(row["bindings"]) for row in runtime["states"]}
    report["diagnostics"] = runtime["diagnostics"]
    control = dict(seed, status=407, headers=CHALLENGE)
    pair = exercise(base, agent, point, control, keep=False)
    save(out/"close-control.json", pair)
    traces = report["close_control"] = {s: observe(r, point, control) for s, r in pair.items()}
    require([traces[s]["resource_actions"] for s in VERSIONS] ==
            [["disconnect_endpoint"]*2, ["disconnect_endpoint"]], "Connection close control")
    (out/"ab2.json").write_bytes((json.dumps(report, ensure_ascii=False, indent=2)+"\n").encode())
    print("AB2 passed. 4 batches, 6 final matches, 6 uninstrumented runs and an independent close control.")


if __name__ == "__main__":
    main()
