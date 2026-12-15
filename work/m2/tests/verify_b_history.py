"""Reproduce B-side evidence from two locally rebuilt M1 directories. No changes to M1."""
from collections import Counter
import argparse
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from extract_paths import (ROOT, DEFAULTS, analyze_side, compile_frontend, digest,
                           frontend, load, save, trace_nodes, verify_versions)
from symexec.machine import Machine
from symexec.terms import check, instance

PAIRS = {"introduce": ("3b44fa37", "c44"), "fix": ("51e4e398", "c28")}
LIMITS = {**DEFAULTS, "max_paths_per_anchor": 8, "max_terminal_paths": 16, "max_steps_per_method": 800}


def require(ok, why):
    if not ok:
        raise AssertionError(why)


def probe(graph, bodies, pair, side):
    # Testing this private predicate in isolation does not imply caller reachability.
    method, = [k for k in bodies if "StreamAllocation#isRecoverable(Ljava/io/IOException;" in k]
    rows = []
    for route in ([False, True] if ";Z)" in method else [None]):
        params = {"0": dict(role="FAULT_OUTCOME", origin="arg0", name="z_ex")}
        if route is not None:
            params["1"] = dict(value=route)
        model = {"parameters": {method: params}}
        states = Machine(bodies, LIMITS, model, [], {}).run(method)
        for exc in ("java.net.SocketTimeoutException", "java.net.ProtocolException"):
            returns = []
            for s in states:
                pc = [*s.conditions, instance(dict(op="var", name="z_ex"), exc)]
                if check(pc, s.symbols, LIMITS["smt_timeout_ms"]) == "INFEASIBLE":
                    continue
                require(not s.limits and s.effects and s.effects[-1]["kind"] == "RETURN_VALUE",
                        f"unresolved predicate {pair}/{side}/{exc}: {s.limits}")
                require(check(pc, s.symbols, LIMITS["smt_timeout_ms"]) == "FEASIBLE", "unresolved SMT")
                returns.append((s.effects[-1]["value"]["value"], trace_nodes(s, graph)))
            expected = (exc.endswith("SocketTimeoutException") and
                        ((pair == "introduce" and side == "new") or
                         (pair == "fix" and (side == "old" or route is True))))
            require(returns and all(val is expected for val, _ in returns), (pair, side, exc, returns))
            rows.append(dict(exception=exc, route_exception=route, returned=expected, trace=returns[0][1]))
    return dict(method=method, scope="isolated predicate only", checks=rows)


def verify(directory, pair, cp, tmp, assets):
    target, change = PAIRS[pair]
    path = directory/"program_analysis.json.gz"
    doc = load(path)
    jars = {s: directory/(s+".jar") for s in ("old", "new")}
    verify_versions(doc, None, jars)
    require(doc["new_version"]["commit_sha"].startswith(target), "unexpected pair")
    evidence = {"m1_analysis_sha256": digest(path), "sides": {}}
    for side, jar in jars.items():
        g = doc["graphs"][side]
        bodies, bad = frontend(tmp, cp, g, jar, [str(assets/"work/jars/okio-1.6.0.jar")])
        result = analyze_side(doc, side, bodies, bad, LIMITS, {}, None)
        anchors = result["anchors"]
        require(len(anchors) == sum(a["side"] == side.upper() for a in doc["affected_calls"]), "anchor omission")
        require(not any(a["exploration_status"] == "FAILED" for a in anchors), "Jimple identity mismatch")
        paths = [p for a in anchors for p in a["paths"]]
        require(len({p["path_id"] for p in paths}) == len(paths), "path id collision")
        require(all(len(a["paths"]) <= LIMITS["max_paths_per_anchor"] for a in anchors), "path cap")
        ids = {c["site"] for c in g["calls"] if "HttpEngine#close()" in c["declared"]}
        close, = [a for a in anchors if a["m1_anchor"] in ids and "HttpEngine#recover(Ljava/io/IOException;" in a["method"]
                  and change in a["related_change_ids"]]
        guards = close["direct_guards"]
        require(close["paths"] and guards, "missing close witness or direct guard")
        for p in close["paths"]:
            trace = p["jimple_nodes"]
            require(all(x["node"] in trace[:trace.index(close["m1_anchor"])] for x in guards),
                    "outer guard dropped")
        require(any("CALL_TARGET_INCOMPLETE" in p["cutoffs"] for p in paths), "missing M1 provenance")
        evidence["sides"][side] = dict(
            version=doc[side+"_version"], anchors=len(anchors),
            anchors_with_paths=sum(bool(a["paths"]) for a in anchors),
            statuses=dict(Counter(a["exploration_status"] for a in anchors)),
            paths=dict(Counter(p["feasibility"] for p in paths)),
            cutoffs=dict(Counter(c for p in paths for c in p["cutoffs"])),
            guard_witness=dict(change_id=change, method=close["method"], node=close["m1_anchor"],
                               direct_guards=guards, sample=close["paths"][0]),
            predicate=probe(g, bodies, pair, side))
    return evidence


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--base", type=Path, default=ROOT/"work/m1/out/b-history")
    p.add_argument("--out", type=Path, default=ROOT/"work/m2/out/b-history.json")
    args = p.parse_args()
    assets = Path(os.getenv("RECOVERY_ASSETS", ROOT/".assets"))
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        cp = compile_frontend(tmp, assets/"work/m1/tools/lib")
        report = {k: verify(args.base/k, k, cp, tmp, assets) for k in PAIRS}
    save(args.out, dict(bounds=LIMITS, histories=report))
    for pair, data in report.items():
        for side, s in data["sides"].items():
            print(pair, side, s["anchors"], s["anchors_with_paths"], s["paths"],
                  [row["returned"] for row in s["predicate"]["checks"]])


if __name__ == "__main__":
    main()
