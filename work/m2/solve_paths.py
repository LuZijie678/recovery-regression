"""M2 final entry point: solve_paths.

Orchestrates:
  1. Optional live runtime state capture via extended StageAgent (--capture-case)
  2. Optional invocation of B's extract_paths.py (when present) or direct consumption of
     path_summaries.json / M1 program_analysis.json[.gz]
  3. Z3 cross-version joint solving with fault models R_i and SameInjectionPoint
     (plus controlled slice-level FALLBACK_ENUM when needed)
  4. Optional live Harness replay verification and calibration statistics
     (sat_execution_failed_count, sat_execution_failed_rate, 407 vs NETWORK_FAULT)

Run from repository root using relative paths, e.g.:
  python work/m2/solve_paths.py \
    --path-summaries work/m2/fixtures/path_summaries_min.json \
    --runtime-states work/m2/fixtures/runtime_states_min.json \
    --out work/m2/out/test_goals.json
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

# Ensure repo-local imports work regardless of invocation working directory.
_M2_DIR = Path(__file__).resolve().parent
if str(_M2_DIR) not in sys.path:
    sys.path.insert(0, str(_M2_DIR))

from solver.contracts import (
    DEFAULT_BOUNDS,
    REPO_ROOT,
    dump_json,
    load_json_auto,
    repo_relative_path,
    sha256_file,
    sha256_json,
    validate_path_summaries,
    validate_runtime_states,
    validate_test_goals,
)
from solver.harness_verifier import verify_test_goals_on_harness
from solver.joint_solver import fallback_from_m1_analysis, solve_path_summaries
from solver.state_capture import capture_runtime_states


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="M2 solve_paths: Z3 cross-version joint constraint & fault solver"
    )
    p.add_argument(
        "--path-summaries",
        type=Path,
        help="Path to B's path_summaries.json (relative to repo root or CWD)",
    )
    p.add_argument(
        "--runtime-states",
        type=Path,
        help="Path to runtime_states.json (MOCK_FIXTURE or AGENT_CAPTURE)",
    )
    p.add_argument(
        "--program-analysis",
        type=Path,
        help="Path to M1 program_analysis.json[.gz] (invokes extract_paths.py if present, else fallback enum)",
    )
    p.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output path for test_goals.json",
    )
    p.add_argument(
        "--capture-case",
        choices=("C1", "C2", "C3", "C4"),
        help="Capture live AGENT_CAPTURE runtime_states.json from Harness before solving",
    )
    p.add_argument("--old-version", default="2.7.5", help="Harness OLD OkHttp version (default: 2.7.5)")
    p.add_argument("--new-version", default="3.2.0", help="Harness NEW OkHttp version (default: 3.2.0)")
    p.add_argument("--old-jar", type=Path, help="Optional explicit OLD JAR path (forwarded to extract_paths.py)")
    p.add_argument("--new-jar", type=Path, help="Optional explicit NEW JAR path (forwarded to extract_paths.py)")
    p.add_argument("--model", type=Path, help="Optional B-side symbolic model JSON (forwarded to extract_paths.py)")
    p.add_argument(
        "--capture-out",
        type=Path,
        help="Where to save captured runtime_states.json when --capture-case is used",
    )
    p.add_argument(
        "--verify-case",
        choices=("C1", "C2", "C3", "C4"),
        help="Run live Harness replay verification for executable goals against this case",
    )
    p.add_argument("--max-sends", type=int, default=DEFAULT_BOUNDS["max_sends"])
    p.add_argument("--max-call-depth", type=int, default=DEFAULT_BOUNDS["max_call_depth"])
    p.add_argument(
        "--max-paths-per-anchor",
        type=int,
        default=DEFAULT_BOUNDS["max_paths_per_anchor"],
    )
    p.add_argument("--smt-timeout-ms", type=int, default=DEFAULT_BOUNDS["smt_timeout_ms"])
    p.add_argument(
        "--no-fallback-enum",
        action="store_true",
        help="Disable slice-level FALLBACK_ENUM when anchors are unsupported/incomplete",
    )
    p.add_argument(
        "--include-reserved-faults",
        action="store_true",
        help="Include reserved fault types (truncate_response) in candidate search",
    )
    return p


def _verify_snapshot_identity(
    runtime_states: dict[str, Any] | None,
    rt_path: Path | None,
    target_doc: dict[str, Any] | None,
    *,
    old_jar: Path | None = None,
    new_jar: Path | None = None,
) -> list[str]:
    """Check version, JAR hash, and snapshot digest consistency across extractor and solver."""
    errors: list[str] = []
    if runtime_states is None:
        return errors

    for side, jar in (("old", old_jar), ("new", new_jar)):
        rt_ver = runtime_states.get(f"{side}_version") or {}
        if target_doc is not None:
            doc_ver = target_doc.get(f"{side}_version") or {}
            for field in ("commit_sha", "jar_sha256"):
                dv = doc_ver.get(field)
                rv = rt_ver.get(field)
                if dv and rv and dv != rv:
                    errors.append(
                        f"STATE_IDENTITY_MISMATCH:{side}.{field} "
                        f"(target={dv!r}, runtime_states={rv!r})"
                    )
        if jar is not None:
            actual_sha = sha256_file(jar)
            rt_sha = rt_ver.get("jar_sha256")
            if rt_sha and rt_sha != actual_sha:
                errors.append(
                    f"JAR_IDENTITY_MISMATCH:{side} "
                    f"(jar={actual_sha!r}, runtime_states={rt_sha!r})"
                )
            if target_doc is not None:
                doc_sha = (target_doc.get(f"{side}_version") or {}).get("jar_sha256")
                if doc_sha and doc_sha != actual_sha:
                    errors.append(
                        f"JAR_IDENTITY_MISMATCH:{side} "
                        f"(jar={actual_sha!r}, target={doc_sha!r})"
                    )

    if target_doc is not None and rt_path is not None:
        ps_rt_sha = target_doc.get("runtime_states_sha256")
        if ps_rt_sha is not None:
            file_sha = sha256_file(rt_path)
            json_sha = sha256_json(runtime_states)
            if ps_rt_sha not in (file_sha, json_sha):
                errors.append(
                    f"SNAPSHOT_DIGEST_MISMATCH "
                    f"(path_summaries={ps_rt_sha!r}, file={file_sha!r}, json={json_sha!r})"
                )

    return errors


def _resolve_runtime_states(
    args: argparse.Namespace,
) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """Resolve a single authoritative runtime_states snapshot and file path for both A and B."""
    if args.capture_case and args.runtime_states:
        return (
            None,
            None,
            "cannot combine --capture-case and --runtime-states; provide only one snapshot source",
        )
    if args.capture_out and not args.capture_case:
        return None, None, "--capture-out requires --capture-case"

    if args.capture_case:
        captured = capture_runtime_states(
            args.capture_case, args.old_version, args.new_version
        )
        rt_path = args.capture_out or (args.out.parent / "runtime_states.captured.json")
        dump_json(rt_path, captured)
        print(f"[solve_paths] captured runtime_states -> {repo_relative_path(rt_path)}")
        # Reload from the exact persisted file so extractor (B) and solver (A) read identical content.
        return load_json_auto(rt_path), rt_path, None

    if args.runtime_states:
        return load_json_auto(args.runtime_states), args.runtime_states, None

    return None, None, None


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    bounds_override = {
        "max_sends": args.max_sends,
        "max_call_depth": args.max_call_depth,
        "max_paths_per_anchor": args.max_paths_per_anchor,
        "smt_timeout_ms": args.smt_timeout_ms,
    }

    runtime_states, rt_path, rt_err = _resolve_runtime_states(args)
    if rt_err:
        print(f"[solve_paths] error: {rt_err}", file=sys.stderr)
        return 2

    if runtime_states is not None:
        errs = validate_runtime_states(runtime_states)
        if errs:
            print(f"[solve_paths] runtime_states validation errors: {errs}", file=sys.stderr)
            return 2

    path_summaries: dict[str, Any] | None = None
    if args.path_summaries:
        path_summaries = load_json_auto(args.path_summaries)
    elif args.program_analysis:
        m1_preview = load_json_auto(args.program_analysis)
        id_errs = _verify_snapshot_identity(
            runtime_states,
            rt_path,
            m1_preview,
            old_jar=args.old_jar,
            new_jar=args.new_jar,
        )
        if id_errs:
            print(f"[solve_paths] snapshot identity mismatch: {id_errs}", file=sys.stderr)
            return 2

        # Check whether B's extract_paths.py exists; invoke it if present.
        extract_script = _M2_DIR / "extract_paths.py"
        if extract_script.is_file():
            derived_summaries = args.out.parent / "path_summaries.generated.json"
            cmd = [
                sys.executable,
                str(extract_script),
                "--program-analysis",
                str(args.program_analysis),
                "--max-sends",
                str(args.max_sends),
                "--max-call-depth",
                str(args.max_call_depth),
                "--max-paths-per-anchor",
                str(args.max_paths_per_anchor),
                "--smt-timeout-ms",
                str(args.smt_timeout_ms),
                "--out",
                str(derived_summaries),
            ]
            if rt_path is not None:
                cmd.extend(["--runtime-states", str(rt_path)])
            if args.model:
                cmd.extend(["--model", str(args.model)])
            if args.old_jar:
                cmd.extend(["--old-jar", str(args.old_jar)])
            if args.new_jar:
                cmd.extend(["--new-jar", str(args.new_jar)])
            subprocess.run(cmd, check=True)
            path_summaries = load_json_auto(derived_summaries)

    if path_summaries is not None:
        errs = validate_path_summaries(path_summaries)
        if errs:
            print(f"[solve_paths] path_summaries validation errors: {errs}", file=sys.stderr)
            return 2
        id_errs = _verify_snapshot_identity(
            runtime_states,
            rt_path,
            path_summaries,
            old_jar=args.old_jar,
            new_jar=args.new_jar,
        )
        if id_errs:
            print(f"[solve_paths] snapshot identity mismatch: {id_errs}", file=sys.stderr)
            return 2
        test_goals = solve_path_summaries(
            path_summaries,
            runtime_states,
            bounds_override=bounds_override,
            enable_fallback_enum=not args.no_fallback_enum,
            include_reserved_faults=args.include_reserved_faults,
        )
    elif args.program_analysis:
        m1_doc = load_json_auto(args.program_analysis)
        test_goals = fallback_from_m1_analysis(
            m1_doc,
            runtime_states,
            bounds_override=bounds_override,
        )
    else:
        print(
            "[solve_paths] error: provide --path-summaries or --program-analysis",
            file=sys.stderr,
        )
        return 2

    if args.verify_case:
        test_goals = verify_test_goals_on_harness(
            test_goals,
            case=args.verify_case,
            old_version=args.old_version,
            new_version=args.new_version,
        )

    errs = validate_test_goals(test_goals)
    if errs:
        print(f"[solve_paths] output validation failed: {errs}", file=sys.stderr)
        return 3

    dump_json(args.out, test_goals)
    summary = test_goals["summary"]
    print(
        f"[solve_paths] wrote {repo_relative_path(args.out)} | "
        f"total={summary['total_goal_pairs']} sat={summary['sat_count']} "
        f"unsat={summary['unsat_count']} no_corresp={summary['no_correspondence_count']} "
        f"unknown={summary['unknown_count']} timeout={summary['timeout_count']} "
        f"fallback={summary['fallback_enum_count']} "
        f"407={summary['by_fault_category']['PROTOCOL_CHALLENGE']['total']} "
        f"net={summary['by_fault_category']['NETWORK_FAULT']['total']}"
    )
    if "pairing" in test_goals:
        pairs = test_goals["pairing"]
        print(
            f"[solve_paths] path_pairs={pairs['path_pairs']} "
            f"effect_comparisons={pairs['effect_comparisons']} "
            f"alignment_checks={pairs['alignment_checks']} "
            f"aligned_pairs={pairs['aligned_pairs']} solver_runs={pairs['solver_runs']} "
            f"solver_cache_hits={pairs['solver_cache_hits']}"
        )
        if summary["no_correspondence_count"]:
            print("[solve_paths] NO_CORRESPONDENCE", {
                k: v for k, v in summary["no_correspondence_by_reason"].items() if v
            })
    if summary["sat_executed_count"] > 0:
        print(
            f"[solve_paths] harness replay: executed_sat={summary['sat_executed_count']} "
            f"failed={summary['sat_execution_failed_count']} "
            f"rate={summary['sat_execution_failed_rate']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
