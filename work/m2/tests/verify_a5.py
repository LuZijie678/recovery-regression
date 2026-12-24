"""Check A4, A5 with A4 snapshots, and freshly captured A5. Probe HTTP 408 separately."""
import argparse
from collections import Counter
import json
from pathlib import Path

from verify_b_phase2 import CASES, HOOKS, M2, OKIO, require
from audit_paths import profile, rows
from extract_paths import capture_bindings, digest, load, save, verify_versions
from solver.contracts import sha256_json, validate_runtime_states
from solver.state_capture import run_side_capture_jar

SIDES = ("old", "new")
ENGINE = "okhttp3.internal.http.HttpEngine"
SOURCE = "okhttp3.internal.http.Http1xStream$AbstractSource"
PROBE = 'L0 1 normal 200 "seed"\nL1 1 status 408 "retry"\nL1 2 normal 200 "ok"\n'


def at(states, side, logical, attempt, stage, method):
    row, = [r for r in states if (r["side"], r["logical"], r["attempt"], r["stage"],
            r["capture_location"]["method_name"]) == (side.upper(), logical, attempt, stage, method)]
    fields = {b["field_name"]: b for b in row["bindings"]}
    require(len(fields) == len(row["bindings"]), (side, logical, method, "duplicate"))
    for name, b in fields.items():
        require(b["origin"] == ("ARG_FIELD" if name.startswith("@parameter") else "THIS_FIELD"), b)
    return row["capture_location"], fields


def normal(name, runtime):
    states = runtime["states"]
    counts = Counter(d["code"] for d in runtime["diagnostics"])
    expected = Counter(FIELD_CAPTURE_UNKNOWN=4, STATE_LOCATION_UNOBSERVED=4)
    if name == "introduce":
        expected["STATE_SOURCE_CHANGED"] = 6  # three fields x two requests, endOfInput signature
    require(counts == expected and len(states) == 16, (name, counts, len(states)))
    for d in runtime["diagnostics"]:
        if d["code"] == "STATE_LOCATION_UNOBSERVED":
            require("sameConnection" in d["message"], d)
        if d["code"] == "STATE_SOURCE_CHANGED":
            require(d["stage"] == "READ_RESP" and d["field_name"] in ("this$0", "this$0.state", "timeout"), d)
    caller = "okhttp3.Call" if name == "introduce" else "okhttp3.RealCall"
    locations = {}
    for side in SIDES:
        for logical in ("L0", "L1"):
            loc, call = at(states, side, logical, 0, "LIB_CALL", "getResponse")
            send_loc, send = at(states, side, logical, 1, "SEND_REQ", "sendRequest")
            follow_loc, follow = at(states, side, logical, 1, "FOLLOWUP", "followUpRequest")
            end_loc, end = at(states, side, logical, 1, "READ_RESP", "endOfInput")
            desc = "()V" if (name, side) == ("introduce", "old") else "(Z)V"
            require(loc["class_name"] == caller and end_loc["class_name"] == SOURCE and
                    end_loc["descriptor"] == desc and send_loc["class_name"] == follow_loc["class_name"] == ENGINE,
                    (name, side, logical, "wrong method"))
            require(call["@parameter0"]["owner_class"] == call["@parameter0.body"]["owner_class"] == "okhttp3.Request"
                    and call["@parameter0"]["object_id"] == call["originalRequest"]["object_id"]
                    and call["@parameter0.body"]["value_kind"] == "NON_NULL_REF"
                    and call["@parameter0.url"]["object_id"] == send["userRequest.url"]["object_id"]
                    and call["@parameter0.method"]["value"] == send["userRequest.method"]["value"] == "POST"
                    and call["@parameter1"]["value"] is False and call["canceled"]["value"] is False
                    and call["client"]["owner_class"] == call["@parameter1"]["owner_class"] == caller,
                    (name, side, logical, "request"))
            require(send["client.readTimeout"]["value"] == 250 and send["userRequest.url.port"]["value"] > 0
                    and send["streamAllocation.connection"]["value_kind"] == "NULL"
                    and send["streamAllocation.connection.streamCount"]["value_kind"] == "UNKNOWN"
                    and send["streamAllocation.connection.streamCount"]["value"].startswith("NULL_PARENT:"), "send")
            code = follow["userResponse.code"]
            require(follow["userResponse"]["value"] == code["owner_class"] == "okhttp3.Response"
                    and code["observation_only"] and code["value"] == 200
                    and follow["streamAllocation.connection"]["value"] == "okhttp3.internal.io.RealConnection"
                    and follow["streamAllocation.connection.route"]["value"] == "okhttp3.Route", "response")
            require(end["this$0"]["owner_class"] == end["timeout"]["owner_class"] == SOURCE
                    and end["this$0.state"]["owner_class"] == end["this$0"]["value"]
                    and end["this$0.state"]["value"] == 5 and end["timeout"]["value_kind"] == "NON_NULL_REF", "stream")
            locations[side] = dict(caller=caller, endOfInput=desc, post=True, forWebSocket=False,
                                   response_observed=200, stream_state=5, read_timeout_ms=250)
    return dict(snapshots=len(states), bindings=sum(len(s["bindings"]) for s in states),
                diagnostics=counts, checks_per_side=locations)


def probe(base, versions, output):
    result = {}
    model = load(M2/"fixtures/okhttp_history_model.json")
    ctx = model["contexts"][ENGINE+"#sameConnection(Lokhttp3/HttpUrl;)Z"]
    for side, hook in zip(SIDES, CASES["fix"][1]):
        states, diags, meta = run_side_capture_jar(
            jar_path=base/"fix"/(side+".jar"), okio_path=OKIO, hooks_path=HOOKS/f"okhttp-{hook}.hooks",
            states_path=HOOKS/"okhttp-history.states", commit_sha=versions[side],
            side=side.upper(), plan_text=PROBE)
        require(all(d["code"] in ("FIELD_CAPTURE_UNKNOWN", "STATE_LOCATION_UNOBSERVED") for d in diags), diags)
        sends = [r["attempt"] for r in states if r["logical"] == "L1" and r["stage"] == "SEND_REQ"]
        codes = [at(states, side, "L1", i, "FOLLOWUP", "followUpRequest")[1]["userResponse.code"]["value"]
                 for i in sends]
        require(sends == [1, 2] and codes == [408, 200], (sends, codes))
        loc, fields = at(states, side, "L1", 1, "FOLLOWUP", "sameConnection")
        require(loc["class_name"] == ENGINE and loc["descriptor"] == "(Lokhttp3/HttpUrl;)Z", loc)
        selected = capture_bindings(dict(states=states), side, ctx)
        require(len(selected) == len(fields) == 9
                and all(b["coordinate"] == "L1/1/FOLLOWUP" and b["capture_location"] == loc
                        for b in selected), "sameConnection selection")
        for key in ("host", "port", "scheme"):
            a, b = (fields[p+"."+key] for p in ("@parameter0", "userRequest.url"))
            require(a["owner_class"] == b["owner_class"] == "okhttp3.HttpUrl"
                    and a["value_kind"] == b["value_kind"] == ("INT" if key == "port" else "STRING_CONST")
                    and a["value"] == b["value"] and a["value"], (a, b))
        result[side] = dict(sends=sends, response_codes=codes, same_connection_attempt=1,
                            compared=["host", "port", "scheme"], equal_values=True)
        if output:
            save(output/f"{side}.json", dict(version=meta, states=states, diagnostics=diags))
    return result


def check_run(args, run, root, a4):
    report = load(root/"phase2.json")
    summaries, samples = {}, {}
    for name, (_, _, expected) in CASES.items():
        h = report["histories"][name]
        src = args.base/name
        snapshot = (args.before if run == "control" else root)/name/"runtime_states.json"
        runtime = load(snapshot)
        ps = samples[name] = load(root/name/"path_summaries.generated.json")
        m1 = src/"program_analysis.json.gz"
        verify_versions(load(m1), runtime, {s: src/(s+".jar") for s in SIDES})
        require(runtime["source"] == "AGENT_CAPTURE" and not validate_runtime_states(runtime), "runtime")
        for key in ("versions", "bounds", "m1_analysis_sha256"):
            require(h[key] == a4[name]["inputs"][key], (name, run, key))
        model = a4[name]["inputs"]["model_sha256"] if run == "before" else digest(M2/"fixtures/okhttp_history_model.json")
        require(h["model_sha256"] == ps["model_sha256"] == model and h["bounds"] == ps["bounds"]
                and h["m1_analysis_sha256"] == ps["m1_analysis_sha256"] == digest(m1)
                and h["runtime_states_sha256"] == ps["runtime_states_sha256"] == digest(snapshot)
                and h["paths_sha256"] == sha256_json(ps), (run, name, "hashes"))
        plan, = h["plans"]
        rep, summary = plan["representative"], h["summary"]
        v = rep["verification"]
        key = sha256_json([rep[k] for k in ("shared_inputs", "setup_hints", "injection_point",
                                          "fault_plan", "observed_difference")])
        require(key == plan["key"] == a4[name]["plans"][0]["key"] and len(plan["goals"]) == summary["sat_count"] == 4
                and summary["sat_executed_count"] == 1 and summary["sat_unexecuted_count"] == 3
                and summary["fallback_enum_count"] == 0 and v["observed_diff_matched"]
                and v["old_injection_activated"] and v["new_injection_activated"], (run, name, "plan"))
        for side, count in zip(SIDES, expected):
            trace = plan["trace"][side]
            require(trace["jar_sha256"] == digest(src/(side+".jar"))
                    and [x["attempt"] for x in trace["requests"]] == list(range(1, count+1))
                    and v["comparison"]["actual"][side] == count, (run, name, side))
        counts = {k: summary[k] for k in ("sat_count", "unsat_count", "no_correspondence_count",
                                         "sat_executed_count", "sat_unexecuted_count")}
        summaries[name] = dict(model_sha256=model, snapshot_sha256=digest(snapshot),
                               snapshots=len(runtime["states"]), plan_key=plan["key"], counts=counts,
                               executed=rep["goal_id"], comparison=v["comparison"])
        feasible = sorted(sha256_json([side, anchor["anchor_id"], p["jimple_nodes"],
                                       p["observed_effects"], p["injection_hooks"]])
                          for side, anchor, p in rows(ps) if p["feasibility"] == "FEASIBLE")
        summaries[name]["feasible_traces_sha256"] = sha256_json(feasible)
        if run == "after":
            summaries[name].update(normal(name, runtime), versions=h["versions"], m1_sha256=digest(m1),
                                   bounds=h["bounds"], fault_plan=rep["fault_plan"], point=rep["injection_point"])
        else:
            require(len(runtime["states"]) == 4, "expected A4 snapshots")
    audit = profile(samples)
    audit.pop("gaps")
    require(audit == report["audit"] and not audit["hook_errors"] and not audit["driver_inputs"], "audit")
    if run == "after":
        index = {p["path_id"]: p for _, _, p in rows(samples["introduce"])}
        for pid, origins in (("old-480-1", ["@parameter0", "@parameter1", "@parameter0.body", "canceled", "client"]),
                             ("old-3239-1", ["this$0", "this$0.state", "timeout"])):
            coord = "L1/0/LIB_CALL" if pid == "old-480-1" else "L1/1/READ_RESP"
            require({f+"@"+coord for f in origins} <= {s["origin"] for s in index[pid]["symbols"]}, pid)
            require(index[pid]["feasibility"] == "UNKNOWN", pid)
        require(audit["primary"].get("STATE_OBSERVATION_ONLY", 0) > 0, "unprotected seed code")
    return dict(histories=summaries, audit=audit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=M2.parent/"m1/out/b-history")
    for key in ("before", "control", "after", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--probe-out", type=Path)
    args = parser.parse_args()
    a4 = load(M2.parents[1]/"docs/evidence/m2/a4-pairing.json")
    result = {r: check_run(args, r, getattr(args, r), a4) for r in ("before", "control", "after")}
    for name in CASES:
        require(len({r["histories"][name]["feasible_traces_sha256"] for r in result.values()}) == 1,
                (name, "changed feasible traces, inspect the delta before acceptance"))
    result["independent_408"] = probe(args.base, result["after"]["histories"]["fix"]["versions"], args.probe_out)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes((json.dumps(result, ensure_ascii=False, indent=2)+"\n").encode())
    print("A5 passed: A4 / same model with old snapshots / A5, two history pairs and isolated 408 probe")


if __name__ == "__main__":
    main()
