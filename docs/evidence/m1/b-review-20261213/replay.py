"""Reproduce the 42-pair review from the versioned pair list with M1's own driver."""

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from audit import check

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3] if (HERE.parents[3] / "work/m1/eval_blind_pairs.py").is_file() else Path.cwd()
sys.path.insert(0, str(REPO / "work/m1"))
sys.path.insert(0, str(REPO / "docs/evidence/m1/b-review-20261208"))
import eval_blind_pairs as driver
import verify_depth_one

CONTROLS = {
    ("okhttp", "3.14.1", "3.14.2"),
    ("httpclient", "4.5.12", "4.5.13"),
    ("httpclient5", "5.1.2", "5.1.3"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def replay_history():
    evidence = json.loads((HERE / "results.json").read_bytes())
    for name in ("introduce", "fix"):
        path = REPO / "docs/evidence/m1/b-history" / name / "program_analysis.json.gz"
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == evidence["history"][name]["sha256"], name)
        print(name, "archive SHA256", hashlib.sha256(data).hexdigest())
        report = json.loads(gzip.decompress(data))
        for side in ("old", "new"):
            verify_depth_one.audit(report, side, name, REPO)
        require(check(path, True) == evidence["history"][name], name + " guard evidence")


def root_sites(graph):
    owners = set(graph["requested_owners"])
    result = {}
    for call in graph["calls"]:
        n = graph["nodes"][call["site"]]
        if n["method"].split("#")[0] in owners:
            result[n["method"], n["unit_index"], call["declared"]] = bool(call["analyzed_targets"])
    return result


def control(pair, out, folder, expected, existing):
    lib, old, new = pair
    disabled = folder / "disabled.json.gz"
    cmd = [
        sys.executable,
        REPO / "work/m1/analyze_changes.py",
        "--change-set",
        folder / "change_set.json",
        "--depth",
        "1",
        "--owner-limit",
        "0",
        "--output",
        disabled,
    ]
    for side, version in [("old", old), ("new", new)]:
        jar, _, classpath = driver.ensure_build(lib, version, out / "builds")
        cmd.extend(["--" + side + "-jar", jar])
        for dep in classpath:
            cmd.extend(["--" + side + "-classpath", dep])
    if not existing or not disabled.is_file():
        subprocess.run(cmd, check=True)
    on, off = [
        json.loads(gzip.decompress(p.read_bytes())) for p in (folder / "program_analysis.json.gz", disabled)
    ]
    for side in ("old", "new"):
        a, b = [root_sites(r["graphs"][side]) for r in (on, off)]
        require(a.keys() == b.keys() and not off["graphs"][side]["expanded_owners"], pair)
        require(
            sum(a.values()) == expected[side]["after"]
            and sum(b.values()) == expected[side]["before"]
            and sum(a[k] and not b[k] for k in a) == expected[side]["newly_resolved"]
            and sum(b[k] and not a[k] for k in a) == expected[side]["lost"],
            pair,
        )
        print(
            pair,
            side,
            "newly resolved",
            sum(a[k] and not b[k] for k in a),
            "lost",
            sum(b[k] and not a[k] for k in a),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-existing", action="store_true", help="Recheck existing pair outputs in --out"
    )
    parser.add_argument("--history-only", action="store_true")
    parser.add_argument("--out", type=Path, default=REPO / "work/m1/out/b1213-replay")
    args = parser.parse_args()
    replay_history()
    if args.history_only:
        return
    out = args.out.resolve()
    baseline = json.loads((REPO / "docs/evidence/m1/blind-cross-library-summary.json").read_bytes())[
        "java_pairs"
    ]
    require(len(baseline) == 42, "expected 42 pairs")
    results = json.loads((HERE / "results.json").read_bytes())["pairs"]
    for row in baseline:
        pair = tuple(row[k] for k in ("library", "old_version", "new_version"))
        key = "{}_{}_to_{}".format(*pair)
        folder = out / "pairs" / key
        metrics = driver.run_pair(*pair, out, depth=1, force_analysis=not args.check_existing)
        metrics["dataset_tasks"] = row["dataset_tasks"]
        require(
            {k: v for k, v in metrics.items() if k != "elapsed_s"}
            == {k: v for k, v in row.items() if k != "elapsed_s"},
            key + " metrics",
        )
        audit = check(folder / "program_analysis.json.gz")
        for side in ("old", "new"):
            require(audit[side]["counts"] == results[key]["audit"][side]["counts"], key + " checks")
        if pair in CONTROLS:
            control(pair, out, folder, results[key]["owner_control"], args.check_existing)
        print(key, "PASS", flush=True)


if __name__ == "__main__":
    main()
