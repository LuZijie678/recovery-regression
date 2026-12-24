"""Summarize path-local UNKNOWN causes and check injection coordinates (B5/B7)."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from extract_paths import load, save
from symexec.hooks import hook_error


def rows(doc):
    for side, result in doc["sides"].items():
        for anchor in result["anchors"]:
            for path in anchor["paths"]:
                yield side, anchor, path


def hook_issues(path, maximum):
    """Check the exported symbol link, including the send immediately before a retry."""
    hooks = path["injection_hooks"]
    if len(hooks) > 1:
        return ["multiple hooks"]
    if not hooks:
        return []
    hook = hooks[0]
    matches = [s for s in path["symbols"] if s["name"] == hook.get("fault_outcome_symbol")]
    if len(matches) != 1 or matches[0]["role"] != "FAULT_OUTCOME":
        return ["unbound fault symbol"]
    kind = {"REF_NULLABLE": "exception", "BV32": "status"}.get(matches[0]["sort"])
    error = hook_error(hook, kind, maximum)
    if error:
        return [error]
    sends = [e for e in path["observed_effects"] if e["kind"] == "SEND_REQUEST"]
    attempts = [e.get("attempt") for e in sends]
    if any(e.get("logical") != hook["logical"] for e in sends):
        return ["logical"]
    if attempts:
        first, inj = attempts[0], hook["attempt"]
        if (any(type(n) is not int or not 1 <= n <= maximum for n in attempts)
                or attempts != list(range(first, first + len(attempts)))
                or (inj not in attempts and first != inj + 1)):
            return ["attempt"]
    return []


def profile(samples):
    """Count a source once per path record, even if read in several units."""
    primary, sources, first, categories, hooks = (Counter() for _ in range(5))
    examples, problems, inputs = {}, [], set()
    by_sample = defaultdict(Counter)
    for label, doc in samples.items():
        for side, anchor, path in rows(doc):
            pid = path["path_id"]
            by_sample[label][path["feasibility"]] += 1
            for sym in path["symbols"]:
                if sym["role"] == "INPUT":
                    inputs.add(sym["origin"])
            if path["injection_hooks"]:
                hooks["with_hook"] += 1
                errors = hook_issues(path, doc["bounds"]["max_sends"])
                if errors:
                    problems.append(dict(sample=label, path=pid, errors=errors))
            else:
                sends = [e for e in path["observed_effects"] if e["kind"] == "SEND_REQUEST"]
                hooks["without_hook"] += 1
                if sends:
                    hooks["sends_without_hook"] += 1
                    if len(sends) > 1 or sends[0].get("attempt", 1) > 1:
                        hooks["possible_retry_without_hook"] += 1
                        hooks[path.get("retry_check", "NOT_CHECKED")] += 1
            if path["feasibility"] != "UNKNOWN":
                continue
            if "path_issues" not in path:
                raise ValueError("Regenerate path summaries with B5 provenance before grouping")
            tail = path["path_condition"][-1]
            primary[tail["reason"]] += 1
            seen = set()
            for issue in path["path_issues"]:
                code, detail = issue["code"], issue["detail"]
                if code not in {"UNBOUND_PARAMETER", "STATE_MISSING", "UNKNOWN_CALL"}:
                    continue
                key = (anchor["method"], code, detail)
                if key in seen:
                    continue
                seen.add(key)
                sources[key] += 1
                if code == tail["reason"] and str(issue["node"]) == tail["site"]:
                    first[key] += 1
                steps = path["jimple_nodes"].index(issue["node"]) + 1
                if key not in examples or steps < examples[key]["prefix_length"]:
                    examples[key] = dict(sample=label, side=side, path_id=pid,
                                         method=issue["method"], node=issue["node"],
                                         unit_index=issue["unit_index"], prefix_length=steps)
    gaps = []
    for key, count in sorted(sources.items(), key=lambda item: (-item[1], item[0])):
        root, code, source = key
        kind = "STATE" if code == "STATE_MISSING" else "INTERNAL"
        categories[code] += 1
        gaps.append(dict(root=root, code=code, source=source, role=kind, records=count,
                         primary_records=first[key], example=examples[key]))
    return dict(path_counts=dict(by_sample), primary=primary, unique_gaps=len(gaps),
                unique_by_code=categories, driver_inputs=sorted(inputs), hooks=hooks,
                hook_errors=problems, gaps=gaps)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", nargs=2, action="append", required=True, metavar=("NAME", "PATH"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    docs = {name: load(Path(path)) for name, path in args.sample}
    if len(docs) != len(args.sample):
        parser.error("duplicate sample name")
    report = profile(docs)
    save(args.out, report)
    print("primary", dict(report["primary"]), "unique gaps", report["unique_gaps"])
    if report["hook_errors"]:
        raise SystemExit("invalid hook(s), see report")
