"""Recheck depth-one M1 outputs against their own CFG, PDG and bytecode manifests."""

import argparse
import gc
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


if not __debug__:
    raise RuntimeError("Run without -O so every structural assertion is checked.")


def inspect_side(r, side, history):
    g = r["graphs"][side]
    ns = g["nodes"]
    hits = {a["anchor"]: a for a in r["affected_calls"] if a["side"] == side.upper()}
    calls = {c["site"]: c for c in g["calls"]}
    count = Counter(
        anchors=len(hits),
        owners=len(g["expanded_owners"]),
        associations=sum(len(a["change_ids"]) for a in hits.values()),
    )
    examples = {}

    def example(key, node, **kw):
        examples.setdefault(key, dict(method=ns[node]["method"], line=ns[node].get("line"), id=node, **kw))

    assert g["status"] in ["PARTIAL", "OK"] and g["max_call_depth"] == 1 and g["methods"]
    assert set(g["owners"]) == set(g["requested_owners"]) | set(g["expanded_owners"])
    assert len(g["expanded_owners"]) <= g["expansion_limits"]["owners"]
    expanded = set(g["expanded_owners"])

    def extra(method):
        return method.split("#")[0] in expanded

    flow = {(u, v) for u, v, k in g["cfg_edges"] if k in ("NORMAL", "BRANCH")}
    exceptional = {u for u, v, k in g["cfg_edges"] if k == "EXCEPTION"}
    labels = defaultdict(list)
    for u, v, label in g["branches"]:
        if (u, v) not in flow:
            count["invalid_branch"] += 1
        labels[u].append({"target": v, "label": label})
    direct = defaultdict(set)
    entries = set()
    returns = set()
    exceptions = set()
    sources = defaultdict(set)
    catches = set()
    summaries = set()
    for u, v, k, *rest in g["pdg_edges"]:
        if k == "CAUGHT_VALUE":
            catches.add((u, v))
        if k == "LAMBDA_FACTORY_SUMMARY":
            summaries.add((u, v))
        if k == "CONTROL" and ns[u]["kind"] == "GUARD":
            direct[v].add(u)
        if k == "CALL_ENTER":
            entries.add((u, v, rest[0]))
        if k == "RETURN":
            returns.add((v, rest[0]))
        if k == "EXCEPTION_RETURN":
            exceptions.add((u, v, rest[0]))
        if ns[v]["kind"] == "CALL_OUTCOME":
            sources[v].add(u)
    for u, c in calls.items():
        if c["resolution"] == "LAMBDA_FACTORY":
            assert (u, c["outcome"]) in summaries
            if c.get("lambda_entry") is not None:
                assert g["methods"][c["lambda_target"]]["entry"] == c["lambda_entry"]
            count["factories"] += 1
            if c.get("lambda_entry") is not None:
                count["factory_in_graph"] += 1
            example("factory", u, target=c["lambda_target"])
        if "lambda_factory" in c:
            count["sam_calls"] += 1
            factory = calls[c["lambda_factory"]]
            assert factory["sam"] == c["declared"] and factory["lambda_target"] in c["targets"]
            if c["analyzed_targets"]:
                count["sam_linked"] += 1
                example("sam", u, target=factory["lambda_target"])
                if u in hits:
                    count["sam_affected"] += 1
                for m in c["analyzed_targets"]:
                    callee = g["methods"][m]
                    assert (u, callee["entry"], u) in entries
                    assert (callee["exception_exit"], c["outcome"], u) in exceptions
                    if any(ns[n]["kind"] == "RETURN" for n in callee["units"]):
                        assert (c["outcome"], u) in returns
        if not extra(ns[u]["method"]) and any(extra(m) for m in c["analyzed_targets"]):
            count["root_to_extra"] += 1
            if u in hits:
                count["affected_to_extra"] += 1
            example("expanded", u, target=next(m for m in c["analyzed_targets"] if extra(m)))
        if history and u in hits:
            target = c["declared"]
            for key, pattern in [
                ("socket", "#closeQuietly(Ljava/net/Socket;)V"),
                ("release", "#release("),
                ("pool", "#connectionBecameIdle("),
                ("discard", "#noNewStreams()V"),
                ("failed", "#connectionFailed("),
            ]:
                if pattern in target:
                    example(key, u, target=target)
                    count[key] += 1
    normal = defaultdict(list)
    for u, v in flow:
        normal[u].append(v)
    related = defaultdict(set)
    for i, c in enumerate(r["stage_candidates"]):
        if c["side"] != side.upper() or c["status"] != "HEURISTIC_CANDIDATE":
            continue
        assert not history and not g["hook_table"]
        count["candidates"] += 1
        stage = c["stage"]
        count["candidate_" + stage] += 1
        point = c["hook_nodes"][0]
        if c["match_basis"] == "IO_CATCH":
            assert any(t[3] == point and t[4] in c["evidence"]["exceptions"] for t in g["traps"])
        if c["match_basis"] == "JDK_IO_SIGNATURE":
            assert calls[point]["declared"] == c["evidence"]["target"]
        if c["match_basis"] == "IO_HANDLER_REENTRY":
            handler = c["evidence"]["handler"]
            assert (calls[point]["outcome"], handler) in catches
            assert any(t[1] <= point < t[2] and t[3] == handler for t in g["traps"])
            pending = [handler]
            seen = set()
            while pending:
                x = pending.pop()
                if x in seen:
                    continue
                seen.add(x)
                pending.extend(normal[x])
            assert point in seen
        if c["affected_anchors"]:
            count["linked_candidates"] += 1
            count["linked_" + stage] += 1
            example(stage, c["hook_nodes"][0], basis=c["match_basis"], evidence=c["evidence"])
        for anchor in c["affected_anchors"]:
            assert anchor in hits
            related[anchor].add(i)
    for u, h in hits.items():
        s = set(h["backward_slice"])
        count["orphan"] += sum(1 for n in s if ns[n]["kind"] == "CALL_OUTCOME" and sources[n].isdisjoint(s))
        if not history:
            assert related[u] == set(h["stage_candidate_indices"])
            for i in related[u]:
                assert s.intersection(r["stage_candidates"][i]["hook_nodes"])
            if related[u]:
                count["linked_anchors"] += 1
        details = h["guard_details"]
        assert [d["node"] for d in details] == h["guards"]
        ports = h.get("guards_by_port", {"site": h["guards"]})
        if u in calls:
            assert set(h["direct_control_guards"]) == direct[u]
        for port, ids in ports.items():
            assert [d["node"] for d in details if port in d["ports"]] == ids
        count["guard_rows"] += len(details)
        if any(d["direct_labels"] for d in details):
            count["direct_anchors"] += 1
        for d in details:
            n = d["node"]
            assert n in s and ns[n]["kind"] == "GUARD" and d["branches"] == labels[n]
            if d["direct_labels"]:
                assert n in direct[u] and set(d["direct_labels"]) <= {b["label"] for b in labels[n]}
                count["direct_rows"] += 1
                example("guard", u, guard_line=ns[n].get("line"), labels=d["direct_labels"])
            elif n in direct[u]:
                count["direct_without_label"] += 1
                if n in exceptional:
                    count["unlabelled_with_exception_exit"] += 1
                example(
                    "no_polarity",
                    u,
                    guard_id=n,
                    guard_line=ns[n].get("line"),
                    exception_successor=n in exceptional,
                )
    return {
        "status": g["status"],
        "counts": dict(count),
        "examples": examples,
        "expanded": g["expanded_owners"],
    }


def check(p, history=False):
    with gzip.open(p, "rt", encoding="utf8") as f:
        r = json.load(f)
    row = {"sha256": digest(p)}
    for side in ("old", "new"):
        row[side] = inspect_side(r, side, history)
        if not history:
            assert r["graphs"][side]["actual_jar_sha256"] == r[side + "_version"]["jar_sha256"]
            assert any(
                d["code"] == "ARTIFACT_PROVENANCE_DECLARED" and d["side"] == side.upper()
                for d in r["diagnostics"]
            )
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    run = args.repo / "work/m1/out/b1213"
    args.output.mkdir(parents=True, exist_ok=True)
    for folder, history in [(args.repo / "docs/evidence/m1/b-history", True), (run / "pairs", False)]:
        for p in sorted(folder.glob("*/program_analysis.json.gz")):
            dest = args.output / (p.parent.name + ".json")
            if dest.exists() and json.loads(dest.read_bytes())["sha256"] == digest(p):
                continue
            row = check(p, history)
            dest.write_text(json.dumps(row, indent=2, ensure_ascii=False), encoding="utf8")
            print(p.parent.name, [row[s]["counts"]["anchors"] for s in ("old", "new")], flush=True)
            gc.collect()


if __name__ == "__main__":
    main()
