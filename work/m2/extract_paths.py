"""B-side CLI. Validate frozen M1 identities, export typed Jimple, and summarize paths."""
import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from symexec.machine import Machine
from symexec.hooks import check_repeated_send, proven_retry
from symexec.terms import check

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEFAULTS = dict(max_sends=3, max_call_depth=4, max_paths_per_anchor=200,
                smt_timeout_ms=2000, max_visits=4, max_path_steps=160,
                max_steps_per_method=3000, max_terminal_paths=200)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def load(path):
    data = path.read_bytes()
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    return json.loads(data.decode("utf-8-sig"))


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    if path.suffix == ".gz":
        data = gzip.compress(data, mtime=0)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(data)
    Path(stream.name).replace(path)


def verify_versions(analysis, runtime, jars):
    if analysis.get("schema_version") != 1 or analysis.get("status") not in ("OK", "PARTIAL"):
        raise ValueError("M1_FAILED_OR_WRONG_SCHEMA")
    if runtime is not None and (runtime.get("schema_version") != 1 or
                                not runtime.get("seed_test_id") or not isinstance(runtime.get("states"), list) or
                                runtime.get("source") not in ("MOCK_FIXTURE", "AGENT_CAPTURE")):
        raise ValueError("INVALID_RUNTIME_STATES")
    for side, jar in jars.items():
        meta = analysis[side+"_version"]
        graph = analysis["graphs"][side]
        if graph.get("status") == "FAILED":
            raise ValueError("M1_GRAPH_FAILED:" + side)
        sha = digest(jar)
        if not meta.get("commit_sha") or meta.get("jar_sha256") != sha or graph.get("actual_jar_sha256", sha) != sha:
            raise ValueError("JAR_IDENTITY_MISMATCH:" + side)
        if runtime is not None:
            sample = runtime[side+"_version"]
            if any(meta[k] != sample.get(k) for k in ("commit_sha", "jar_sha256")):
                raise ValueError("STATE_IDENTITY_MISMATCH:" + side)


def capture_bindings(runtime, side, context):
    if not runtime or not context:
        return []
    return [dict(b, coordinate=f'{row["logical"]}/{row["attempt"]}/{row["stage"]}',
                 capture_location=row.get("capture_location"))
            for row in runtime["states"] if row["side"] == side.upper()
            and type(row.get("attempt")) is int and type(context.get("attempt")) is int
            and all(row[k] == context[k] for k in ("logical", "attempt", "stage"))
            and ("capture_location" not in context or context["capture_location"] == row.get("capture_location"))
            for b in row["bindings"]
            if not context.get("capture_location") or b.get("origin") == context.get("origins", {}).get(
                b["field_name"],
                "ARG_FIELD" if b["field_name"].startswith("@parameter") else "THIS_FIELD")]


def jdk(tool):
    home = os.getenv("JAVA_HOME")
    return str(Path(home)/"bin"/tool) if home else tool


def compile_frontend(tmp, lib):
    cp = os.pathsep.join(str(lib / name) for name in ("soot-4.5.0-all.jar", "gson-2.8.2.jar"))
    src = HERE/"src/cn/wu/m2/sym/TypedJimple.java"
    subprocess.run([jdk("javac"), "-proc:none", "--release", "17", "-encoding", "UTF-8",
                    "-cp", cp, "-d", str(tmp), str(src)], check=True)
    return os.pathsep.join([str(tmp), cp])


def frontend(tmp, cp, graph, jar, extra):
    request = tmp/"input.json"
    result = tmp/"output.json"
    save(request, dict(methods=sorted(graph["methods"]),
                       classpath=os.pathsep.join([str(jar.resolve()), *extra])))
    subprocess.run([jdk("java"), "-Dfile.encoding=UTF-8", "-cp", cp, "cn.wu.m2.sym.TypedJimple",
                    str(request), str(result)], check=True)
    data = load(result)
    # Never infer correspondence by source line. Reject reordered or changed units.
    bad = {}
    for name, meta in graph["methods"].items():
        body = data.get(name, {})
        units = body.get("units", [])
        if not units:
            bad[name] = "MISSING_BODY"
        elif len(units) != len(meta["units"]) or any(
                graph["nodes"][n].get("unit_index") != i or
                graph["nodes"][n].get("text") != units[i]["text"]
                for i, n in enumerate(meta["units"])):
            bad[name] = "JIMPLE_IDENTITY_MISMATCH"
    for name in bad:
        data.pop(name, None)
    return data, bad


def m1_limits(doc, side, graph):
    by_node = defaultdict(set)
    # M1 creates a standby summary edge even for every resolved direct call.
    # Only walks at the depth limit take it (dependence.py, Graph.walk).
    standby = {e[0] for e in graph.get("pdg_edges", []) if e[2] == "DEPTH_CUTOFF_SUMMARY"}
    if graph.get("max_call_depth") == 0:
        for site in standby:
            by_node[site].add("DEPTH_CUTOFF_SUMMARY")
    fields = set()
    for d in doc.get("diagnostics", []):
        if d.get("side") != side.upper():
            continue
        code = d["code"]
        if code in ("CALL_TARGET_INCOMPLETE", "DEPTH_CUTOFF_SUMMARY"):
            if "node" in d:
                by_node[d["node"]].add(code)
            for site in d.get("sites", []):
                by_node[site].add(code)
        elif code == "HEAP_SCOPE_LIMIT":
            for k in ("example_read", "example_write"):
                if k in d:
                    by_node[d[k]].add(code)
            if d.get("field"):
                fields.add(d["field"])
        elif code == "DEPTH_LIMIT":
            for site in d.get("sites", []):
                by_node[site].add("M1_DEPTH_CUTOFF")
                if site in standby:
                    by_node[site].add("DEPTH_CUTOFF_SUMMARY")
    if fields:
        for n in graph["nodes"]:
            # M1 already supplies the exact fields, including the array marker [].
            if fields.intersection(n.get("reads", ())) or fields.intersection(n.get("writes", ())):
                by_node[n["id"]].add("HEAP_SCOPE_LIMIT")
    return by_node


def stages_for(doc, side, anchor, model, diagnostics):
    out = []
    for idx in anchor.get("stage_candidate_indices", []):
        row = doc["stage_candidates"][idx]
        if row["side"] != side.upper():
            raise ValueError("CROSS_SIDE_STAGE")
        stage = row["stage"]
        if stage == "RETRY":
            # A loop in a handler does not prove a retry. Require a paired trace
            # and an explicit retry predicate in the backward slice.
            evidence = model.get("retry_evidence", {}).get(side, {}).get(str(anchor["anchor"]), {})
            if not proven_retry(evidence, anchor, doc.get(side+"_version", {})):
                diagnostics.append(dict(code="RETRY_CANDIDATE_REJECTED", stage_index=idx))
                continue
            out.append(dict(stage=stage, method=row.get("method"), stage_index=idx,
                            logical=evidence["logical"], attempt=evidence["attempt"] + 1,
                            guard=evidence["guard"], boundary_candidates=[]))
            continue
        out.append(dict(stage=stage, method=row.get("method"), stage_index=idx,
                        boundary_candidates=row.get("boundary_candidates", [])))
    return out


def trace_nodes(state, graph):
    return [graph["methods"][method]["units"][pc] for method, pc in state.trace]


def make_path(state, graph, limits, status):
    nodes = trace_nodes(state, graph)
    inherited = sorted({code for n in nodes for code in limits.get(n, ())})
    # M1 describes the scope of static analysis. M2 checks this specific trace.
    # Preserve both in cutoffs, but never use a static warning as an SMT reason.
    local = list(state.limits)
    if status in ("UNKNOWN", "TIMEOUT") and "SMT_" + status not in local:
        local.append("SMT_" + status)
    if status != "INFEASIBLE" and "SMT_TIMEOUT" in local:
        status = "TIMEOUT"
    elif status == "FEASIBLE" and local:
        status = "UNKNOWN"
    pc = list(state.conditions)
    issues = [dict(code=code, method=m, unit_index=i, detail=detail,
                   node=graph["methods"][m]["units"][i])
              for code, m, i, detail in state.issues]
    if status in ("UNKNOWN", "TIMEOUT"):
        reason = "SMT_TIMEOUT" if status == "TIMEOUT" else local[0]
        site = next((d["node"] for d in issues if d["code"] == reason), nodes[-1])
        pc.append(dict(op="unknown", reason=reason, site=str(site)))
    return dict(feasibility=status, symbols=list(state.symbols.values()), path_condition=pc,
                path_issues=issues,
                fault_updates=list(state.fault_updates),
                observed_effects=list(state.effects), injection_hooks=list(state.hooks),
                cutoffs=local + inherited, jimple_nodes=nodes)


def analyze_side(doc, side, bodies, bad, bounds, model, runtime):
    graph = doc["graphs"][side]
    stages = defaultdict(set)
    for row in doc.get("stage_candidates", []):
        if row["side"] == side.upper() and row.get("status") == "STATIC_MATCH":
            stages[row["method"]].add(row["stage"])
    limits = m1_limits(doc, side, graph)
    grouped = defaultdict(list)
    for anchor in doc["affected_calls"]:
        if anchor["side"] == side.upper():
            node = graph["nodes"][anchor["anchor"]]
            grouped[node["method"]].append((anchor, node))
    out, diags = [], []
    for method, group in grouped.items():
        context = model.get("contexts", {}).get(method, model.get("context"))
        machine = Machine(bodies, bounds, model, capture_bindings(runtime, side, context), stages)
        by_pc = defaultdict(list)
        if method in bodies:
            for state in machine.run(method):
                status = check(state.conditions, state.symbols, bounds["smt_timeout_ms"])
                if status == "INFEASIBLE":
                    machine.diag["UNSAT_PRUNED", method, state.pc, ""] += 1
                    continue
                path = make_path(state, graph, limits, status)
                for hit in state.hits:
                    by_pc[hit].append(path)
        for (code, source, pc, detail), count in sorted(machine.diag.items()):
            diags.append(dict(code=code, root=method, method=source, unit_index=pc,
                              detail=detail, count=count))
        for anchor, node in group:
            aid = anchor["anchor"]
            idx = "exception_exit" if node["kind"] == "EXCEPTION_EXIT" else node.get("unit_index")
            annotations = []
            candidates = stages_for(doc, side, anchor, model, annotations)
            hits = by_pc[idx]
            # A path may encounter another limited operation after the anchor or
            # inside a callee outside the backward slice. It still limits coverage.
            scope = set(anchor.get("backward_slice", ()))
            scope.add(aid)
            for path in hits:
                scope.update(path["jimple_nodes"])
            inherited = sorted({code for n in scope for code in limits.get(n, ())})
            if inherited:
                annotations.append(dict(code="M1_INCOMPLETE_PROPAGATED", reasons=inherited))
            bound_codes = sorted(machine.truncated)
            if len(hits) > bounds["max_paths_per_anchor"]:
                bound_codes.append("PATH_LIMIT")
            if bound_codes:
                annotations.append(dict(code="BOUND_CUTOFF", reasons=bound_codes))
            paths = []
            evidence = model.get("retry_evidence", {}).get(side, {}).get(str(aid), {})
            for i, path in enumerate(hits[:bounds["max_paths_per_anchor"]]):
                row = dict(path, path_id=f"{side}-{aid}-{i+1}")
                retry = check_repeated_send(row, evidence, anchor, doc.get(side+"_version", {}))
                if retry:
                    row["retry_check"] = retry
                    if retry != "TRACE_CONFIRMED":
                        annotations.append(dict(code="RETRY_CANDIDATE_REJECTED",
                                                path_id=row["path_id"], reason=retry))
                paths.append(row)
            for path in paths:
                if path["feasibility"] == "TIMEOUT":
                    annotations.append(dict(code="SMT_TIMEOUT", path_id=path["path_id"]))
            if method in bad:
                annotations.append(dict(code=bad[method]))
                status = "FAILED"
            elif bound_codes or inherited or any(p["feasibility"] != "FEASIBLE" for p in paths):
                status = "PARTIAL_BOUNDED"
            elif any(k[0] != "UNSAT_PRUNED" for k in machine.diag):
                status = "PARTIAL_BOUNDED" if paths else "UNSUPPORTED"
            else:
                status = "COMPLETE"
            if not paths:
                annotations.append(dict(code="NO_PATH_WITHIN_MODEL"))
            # A uses anchor_id equality for pairing. Node numbers are side-local.
            out.append(dict(anchor_id=f"{side}:{aid}", m1_anchor=aid, method=method,
                            unit_index=node.get("unit_index"), kind=node["kind"],
                            related_change_ids=anchor["change_ids"], stage_candidates=candidates,
                            direct_guards=[dict(node=g["node"], labels=g["direct_labels"])
                                           for g in anchor.get("guard_details", []) if g.get("direct_labels")],
                            exploration_status=status, paths=paths, diagnostics=annotations))
    return dict(anchors=sorted(out, key=lambda a: a["m1_anchor"]), diagnostics=diags)

def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--program-analysis", type=Path, required=True)
    p.add_argument("--runtime-states", type=Path)
    p.add_argument("--model", type=Path, default=os.getenv("M2_MODEL"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--lib-dir", type=Path, default=Path(os.getenv("RECOVERY_ASSETS", ROOT/".assets"))/"work/m1/tools/lib")
    for side in ("old", "new"):
        p.add_argument("--"+side+"-jar", type=Path, default=os.getenv("M2_"+side.upper()+"_JAR"))
        p.add_argument("--"+side+"-classpath", default=os.getenv("M2_"+side.upper()+"_CLASSPATH", ""))
    for name, value in DEFAULTS.items():
        p.add_argument("--"+name.replace("_", "-"), type=int, default=value)
    return p.parse_args()


def main():
    args = parse_args()
    doc = load(args.program_analysis)
    runtime = load(args.runtime_states) if args.runtime_states else None
    model = load(args.model) if args.model else {}
    bounds = {key: getattr(args, key) for key in DEFAULTS}
    if min(v for k, v in bounds.items() if k != "max_call_depth") < 1 or bounds["max_call_depth"] < 0:
        raise ValueError("invalid bounds")
    jars = {s: getattr(args, s+"_jar") or args.program_analysis.parent/(s+".jar") for s in ("old", "new")}
    if args.out.resolve() in [p.resolve() for p in (args.program_analysis, args.runtime_states,
                                                    args.model, *jars.values()) if p]:
        raise ValueError("output overlaps input")
    verify_versions(doc, runtime, jars)
    out = dict(schema_version=1, old_version=doc["old_version"], new_version=doc["new_version"],
               m1_analysis_sha256=digest(args.program_analysis), bounds=bounds, sides={}, diagnostics=[],
               runtime_states_sha256=digest(args.runtime_states) if runtime is not None else None,
               model_sha256=digest(args.model) if args.model else None)
    if doc["status"] != "OK":
        out["diagnostics"].append(dict(code="M1_INCOMPLETE_PROPAGATED", status=doc["status"]))
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        cp = compile_frontend(tmp, args.lib_dir)
        for side, jar in jars.items():
            graph = doc["graphs"][side]
            extras = [str(Path(x).resolve(strict=True)) for x in getattr(args, side+"_classpath").split(os.pathsep) if x]
            if not extras:
                assets = Path(os.getenv("RECOVERY_ASSETS", ROOT/".assets"))
                search_dirs = (assets/"work/jars", assets/"work/jars/blind", assets/"work/harness/lib")
                for dep in graph.get("classpath", []):
                    dep_name = Path(dep).name
                    found = next((d/dep_name for d in search_dirs if (d/dep_name).is_file()), None)
                    if found is not None:
                        extras.append(str(found.resolve()))
                    else:
                        raise ValueError("MISSING_CLASSPATH: supply --"+side+"-classpath")
            bodies, bad = frontend(tmp, cp, graph, jar, extras)
            summary = analyze_side(doc, side, bodies, bad, bounds, model, runtime)
            out["sides"][side] = summary
            print(side, len(summary["anchors"]), dict(Counter(a["exploration_status"] for a in summary["anchors"])))
            for a in summary["anchors"]:
                for d in a["diagnostics"]:
                    if d["code"] != "NO_PATH_WITHIN_MODEL":
                        out["diagnostics"].append(dict(d, side=side.upper(), anchor=a["m1_anchor"]))
    save(args.out, out)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        print("extract_paths:", str(exc) if isinstance(exc, ValueError) else type(exc).__name__, file=sys.stderr)
        sys.exit(2)
