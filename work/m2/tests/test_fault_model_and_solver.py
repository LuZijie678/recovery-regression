"""Unit and integration tests for M2 fault models, SameInjectionPoint, and Z3 joint solver."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_M2_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _M2_DIR.parents[1]
if str(_M2_DIR) not in sys.path:
    sys.path.insert(0, str(_M2_DIR))

from solver.contracts import (
    load_json_auto,
    validate_path_summaries,
    validate_runtime_states,
    validate_test_goals,
)
from solver.fault_model import align_injection_points, fault_plan_to_server_text
from solver.joint_solver import (
    compare_observed_effects,
    fallback_from_m1_analysis,
    solve_path_summaries,
)


class TestFaultModelAndJointSolver(unittest.TestCase):
    def setUp(self) -> None:
        self.fixtures_dir = _M2_DIR / "fixtures"
        self.rt_states = load_json_auto(self.fixtures_dir / "runtime_states_min.json")
        self.path_sums = load_json_auto(self.fixtures_dir / "path_summaries_min.json")

    def test_checkpoint1_fixtures_valid(self) -> None:
        self.assertEqual(validate_runtime_states(self.rt_states), [])
        self.assertEqual(validate_path_summaries(self.path_sums), [])

    def test_checkpoint1_joint_solving_all_categories(self) -> None:
        out = solve_path_summaries(self.path_sums, self.rt_states)
        self.assertEqual(validate_test_goals(out), [])

        goals = out["goals"]
        summary = out["summary"]

        # 1. C1 read timeout -> SAT with withhold_response and delay_ms >= read_timeout + 500
        c1_goals = [g for g in goals if g["old_path_id"] == "old_c1_no_retry"]
        self.assertTrue(c1_goals)
        c1_sat = [g for g in c1_goals if g["solver_status"] == "SAT"]
        self.assertEqual(len(c1_sat), 1)
        self.assertEqual(c1_sat[0]["fault_plan"]["fault_type"], "withhold_response")
        self.assertEqual(c1_sat[0]["fault_category"], "NETWORK_FAULT")
        self.assertEqual(c1_sat[0]["shared_inputs"]["u_read_timeout_ms"], 250)
        self.assertEqual(c1_sat[0]["fault_plan"]["delay_ms"], 1000)
        self.assertGreaterEqual(
            c1_sat[0]["fault_plan"]["delay_ms"],
            c1_sat[0]["shared_inputs"]["u_read_timeout_ms"] + 500,
        )

        # 2. 407 proxy authenticator choice -> SAT & PROTOCOL_CHALLENGE
        g407 = [g for g in goals if g["old_path_id"] == "old_407_proxy_auth"]
        self.assertEqual(len(g407), 1)
        self.assertEqual(g407[0]["solver_status"], "SAT")
        self.assertEqual(g407[0]["fault_category"], "PROTOCOL_CHALLENGE")
        self.assertEqual(g407[0]["observed_difference"]["category"], "AUTHENTICATOR_CHOICE")
        self.assertEqual(g407[0]["fault_plan"]["status"], 407)
        self.assertIn("Proxy-Authenticate", g407[0]["fault_plan"]["headers"])

        # 3. C3 408 retry -> SAT & NETWORK_FAULT
        g408 = [g for g in goals if g["old_path_id"] == "old_408_no_retry"]
        self.assertEqual(len(g408), 1)
        self.assertEqual(g408[0]["solver_status"], "SAT")
        self.assertEqual(g408[0]["fault_category"], "NETWORK_FAULT")
        self.assertEqual(g408[0]["fault_plan"]["status"], 408)

        # 4. Unknown expression -> conservatively downgraded to UNKNOWN (never SAT!)
        g_unk = [
            g for g in goals
            if g["old_path_id"] == "old_with_unknown" and g["generation_source"] == "JOINT_SMT"
        ]
        self.assertEqual(len(g_unk), 1)
        self.assertEqual(g_unk[0]["solver_status"], "UNKNOWN")

        # 5. No correspondence -> injection_point is None + diagnostic emitted + separated from unsat_count
        g_nc = [g for g in goals if g["old_path_id"] == "old_connect_only"]
        self.assertEqual(len(g_nc), 1)
        self.assertIsNone(g_nc[0]["injection_point"])
        self.assertEqual(g_nc[0]["solver_status"], "NOT_SOLVED")
        self.assertTrue(g_nc[0].get("no_correspondence"))
        self.assertEqual(summary["no_correspondence_count"], 1)
        self.assertEqual(summary["unsat_count"], 0)
        self.assertTrue(any(d["code"] == "NO_CORRESPONDENCE" for d in out["diagnostics"]))

        # 6. Unsupported anchor -> controlled FALLBACK_ENUM with NOT_SOLVED
        fb_goals = [g for g in goals if g["generation_source"] == "FALLBACK_ENUM"]
        self.assertGreater(len(fb_goals), 0)
        self.assertTrue(all(g["solver_status"] == "NOT_SOLVED" for g in fb_goals))

        # 7. Summary accounts for 407 vs NETWORK_FAULT separately
        self.assertGreaterEqual(summary["by_fault_category"]["PROTOCOL_CHALLENGE"]["sat"], 1)
        self.assertGreaterEqual(summary["by_fault_category"]["NETWORK_FAULT"]["sat"], 2)
        self.assertEqual(summary["fallback_enum_count"], len(fb_goals))

    def test_runtime_state_contradiction_yields_unsat(self) -> None:
        # Flip retryOnConnectionFailure to False in runtime_states -> C1 must become UNSAT
        rt_false = copy.deepcopy(self.rt_states)
        for st in rt_false["states"]:
            for b in st["bindings"]:
                if b["field_name"] == "client.retryOnConnectionFailure":
                    b["value"] = False
        out = solve_path_summaries(self.path_sums, rt_false, enable_fallback_enum=False)
        c1_goals = [g for g in out["goals"] if g["old_path_id"] == "old_c1_no_retry"]
        self.assertEqual(len(c1_goals), 1)
        self.assertEqual(c1_goals[0]["solver_status"], "UNSAT")

    def test_identical_observed_effects_skipped(self) -> None:
        effs = [{"kind": "SEND_REQUEST", "attempt": 1, "method": "GET"}]
        self.assertIsNone(compare_observed_effects(effs, copy.deepcopy(effs)))

    def test_same_injection_point_respects_max_sends(self) -> None:
        oh = [{"stage": "READ_RESP", "logical": "L1", "attempt": 4, "boundary_candidates": ["after_request_body_read"]}]
        nh = [{"stage": "READ_RESP", "logical": "L1", "attempt": 4, "boundary_candidates": ["after_request_body_read"]}]
        self.assertEqual(align_injection_points(oh, nh, max_sends=3), [])
        self.assertEqual(len(align_injection_points(oh, nh, max_sends=4)), 1)

    def test_fault_plan_to_server_text_rendering(self) -> None:
        txt = fault_plan_to_server_text(
            {"fault_type": "withhold_response", "delay_ms": 1500, "subsequent_response": 200},
            {"logical": "L1", "attempt": 1, "boundary": "after_request_body_read"},
            include_seed_l0=True,
        )
        self.assertIn('L0 1 normal 200 "seed connection pool"', txt)
        self.assertIn("L1 1 withhold 1500", txt)
        self.assertIn('L1 2 normal 200 "subsequent"', txt)

    def test_fallback_from_m1_archived_history(self) -> None:
        m1_path = _REPO_ROOT / "docs" / "evidence" / "m1" / "b-history" / "introduce" / "program_analysis.json.gz"
        if not m1_path.is_file():
            self.skipTest("M1 historical archive not present")
        m1_doc = load_json_auto(m1_path)
        out = fallback_from_m1_analysis(m1_doc, self.rt_states)
        self.assertEqual(validate_test_goals(out), [])
        self.assertGreater(out["summary"]["fallback_enum_count"], 0)
        self.assertEqual(out["summary"]["joint_smt_count"], 0)
        self.assertTrue(all(g["generation_source"] == "FALLBACK_ENUM" for g in out["goals"]))

    def test_close_connection_and_reserved_truncate_and_503(self) -> None:
        # Path requiring EOFException at during_response_body -> close_connection (and truncate_response when enabled)
        ps = {
            "schema_version": 1,
            "old_version": {"commit_sha": "old"},
            "new_version": {"commit_sha": "new"},
            "bounds": {"max_sends": 3, "max_call_depth": 4, "max_paths_per_anchor": 200, "smt_timeout_ms": 2000},
            "sides": {
                "old": {
                    "anchors": [
                        {
                            "anchor_id": "A_EOF",
                            "related_change_ids": ["c_eof"],
                            "stage_candidates": [],
                            "exploration_status": "COMPLETE",
                            "paths": [
                                {
                                    "path_id": "old_eof",
                                    "feasibility": "FEASIBLE",
                                    "symbols": [{"name": "z_ex", "role": "FAULT_OUTCOME", "sort": "REF_NULLABLE"}],
                                    "path_condition": [
                                        {"op": "instanceof", "arg": {"op": "var", "name": "z_ex"}, "type_name": "java.io.EOFException"}
                                    ],
                                    "observed_effects": [{"kind": "THROW_ESCAPE", "exception": "java.io.EOFException"}],
                                    "injection_hooks": [{"stage": "READ_RESP", "logical": "L1", "attempt": 1, "boundary_candidates": ["during_response_body"], "fault_outcome_symbol": "z_ex"}],
                                    "cutoffs": [],
                                }
                            ],
                        },
                        {
                            "anchor_id": "A_503",
                            "related_change_ids": ["c_503"],
                            "stage_candidates": [],
                            "exploration_status": "COMPLETE",
                            "paths": [
                                {
                                    "path_id": "old_503",
                                    "feasibility": "FEASIBLE",
                                    "symbols": [{"name": "z_status", "role": "FAULT_OUTCOME", "sort": "BV32"}],
                                    "path_condition": [
                                        {"op": "eq", "left": {"op": "var", "name": "z_status"}, "right": {"op": "const", "sort": "BV32", "value": 503}}
                                    ],
                                    "observed_effects": [{"kind": "RETURN_VALUE", "status": 503}],
                                    "injection_hooks": [{"stage": "FOLLOWUP", "logical": "L1", "attempt": 1, "boundary_candidates": ["request_received"], "fault_outcome_symbol": "z_status"}],
                                    "cutoffs": [],
                                }
                            ],
                        },
                    ]
                },
                "new": {
                    "anchors": [
                        {
                            "anchor_id": "A_EOF",
                            "related_change_ids": ["c_eof"],
                            "stage_candidates": [],
                            "exploration_status": "COMPLETE",
                            "paths": [
                                {
                                    "path_id": "new_eof",
                                    "feasibility": "FEASIBLE",
                                    "symbols": [{"name": "z_ex", "role": "FAULT_OUTCOME", "sort": "REF_NULLABLE"}],
                                    "path_condition": [
                                        {"op": "instanceof", "arg": {"op": "var", "name": "z_ex"}, "type_name": "java.io.EOFException"}
                                    ],
                                    "observed_effects": [{"kind": "RETURN_VALUE", "status": 200}],
                                    "injection_hooks": [{"stage": "READ_RESP", "logical": "L1", "attempt": 1, "boundary_candidates": ["during_response_body"], "fault_outcome_symbol": "z_ex"}],
                                    "cutoffs": [],
                                }
                            ],
                        },
                        {
                            "anchor_id": "A_503",
                            "related_change_ids": ["c_503"],
                            "stage_candidates": [],
                            "exploration_status": "COMPLETE",
                            "paths": [
                                {
                                    "path_id": "new_503",
                                    "feasibility": "FEASIBLE",
                                    "symbols": [{"name": "z_status", "role": "FAULT_OUTCOME", "sort": "BV32"}],
                                    "path_condition": [
                                        {"op": "eq", "left": {"op": "var", "name": "z_status"}, "right": {"op": "const", "sort": "BV32", "value": 503}}
                                    ],
                                    "observed_effects": [{"kind": "SEND_REQUEST", "attempt": 2}],
                                    "injection_hooks": [{"stage": "FOLLOWUP", "logical": "L1", "attempt": 1, "boundary_candidates": ["request_received"], "fault_outcome_symbol": "z_status"}],
                                    "cutoffs": [],
                                }
                            ],
                        },
                    ]
                },
            },
            "diagnostics": [],
        }
        out = solve_path_summaries(ps, None, include_reserved_faults=True)
        ftypes = {g["fault_plan"]["fault_type"] for g in out["goals"] if g["fault_plan"]}
        self.assertIn("close_connection", ftypes)
        self.assertIn("truncate_response", ftypes)
        self.assertIn("reply_status", ftypes)
        g503 = [g for g in out["goals"] if g["old_path_id"] == "old_503"]
        self.assertEqual(g503[0]["fault_category"], "NETWORK_FAULT")
        self.assertEqual(g503[0]["fault_plan"]["status"], 503)

    def test_m1_heuristic_retry_rejected_and_cutoff_propagated(self) -> None:
        m1_mock = {
            "old_version": {"commit_sha": "a"},
            "new_version": {"commit_sha": "b"},
            "diagnostics": [
                {"code": "DEPTH_CUTOFF_SUMMARY", "message": "depth limit hit"},
                {"code": "CALL_TARGET_INCOMPLETE", "message": "open virtual call"},
            ],
            "stage_candidates": [
                {"stage": "RETRY", "source": "HEURISTIC_CANDIDATE", "method": "Cache#evictAll"},
                {"stage": "READ_RESP", "source": "HOOK_TABLE", "method": "HttpEngine#readResponse"},
            ],
        }
        out = fallback_from_m1_analysis(m1_mock)
        diag_codes = {d["code"] for d in out["diagnostics"]}
        self.assertIn("RETRY_CANDIDATE_REJECTED", diag_codes)
        self.assertIn("DEPTH_CUTOFF_SUMMARY", diag_codes)
        self.assertIn("CALL_TARGET_INCOMPLETE", diag_codes)
        self.assertGreater(out["summary"]["fallback_enum_count"], 0)

    def test_fallback_enum_skips_null_stage_and_deduplicates_cartesian_anchors(self) -> None:
        ps = {
            "schema_version": 1,
            "old_version": {"commit_sha": "o"},
            "new_version": {"commit_sha": "n"},
            "bounds": {"max_sends": 3, "max_call_depth": 4, "max_paths_per_anchor": 200, "smt_timeout_ms": 2000},
            "sides": {
                "old": {
                    "anchors": [
                        {
                            "anchor_id": f"old:{i}",
                            "related_change_ids": ["c1"],
                            "stage_candidates": [
                                {"stage": None, "status": "NO_CORRESPONDENCE"},
                                {"stage": "RECOVER_EXCEPTION", "status": "HEURISTIC_CANDIDATE"},
                            ],
                            "exploration_status": "PARTIAL_BOUNDED",
                            "paths": [],
                        }
                        for i in range(4)
                    ]
                },
                "new": {
                    "anchors": [
                        {
                            "anchor_id": f"new:{j}",
                            "related_change_ids": ["c1"],
                            "stage_candidates": [
                                {"stage": None, "status": "NO_CORRESPONDENCE"},
                                {"stage": "RECOVER_EXCEPTION", "status": "HEURISTIC_CANDIDATE"},
                            ],
                            "exploration_status": "PARTIAL_BOUNDED",
                            "paths": [],
                        }
                        for j in range(4)
                    ]
                },
            },
            "diagnostics": [],
        }
        out = solve_path_summaries(ps, None, enable_fallback_enum=True)
        # 4x4=16 anchor pairs must deduplicate globally to at most 6 unique plans (not 16*6=96)
        self.assertEqual(out["summary"]["fallback_enum_count"], 6)

        # Pure NO_CORRESPONDENCE / None stage candidates must emit 0 fallback goals
        ps_none = copy.deepcopy(ps)
        for side in ("old", "new"):
            for a in ps_none["sides"][side]["anchors"]:
                a["stage_candidates"] = [{"stage": None, "status": "NO_CORRESPONDENCE"}]
        out_none = solve_path_summaries(ps_none, None, enable_fallback_enum=True)
        self.assertEqual(out_none["summary"]["fallback_enum_count"], 0)

    def test_solve_paths_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "test_goals.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    "work/m2/solve_paths.py",
                    "--path-summaries",
                    "work/m2/fixtures/path_summaries_min.json",
                    "--runtime-states",
                    "work/m2/fixtures/runtime_states_min.json",
                    "--out",
                    str(out_file),
                ],
                cwd=_REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("[solve_paths] wrote", proc.stdout)
            doc = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(validate_test_goals(doc), [])
            self.assertEqual(doc["summary"]["sat_count"], 3)


if __name__ == "__main__":
    unittest.main()
