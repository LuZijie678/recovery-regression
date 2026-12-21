"""Unit and integration tests for M2 Phase 1 Part A (AB1, A1, A2, A3).

Covers:
  - AB1: Structured observed_difference (category, target, unit, old_value, new_value)
  - A1: Directional replay verification on both release and commit-level JAR entrypoints
        (positive, reverse direction, internal-event-only diff, missing observation,
         C2 no-diff control, single-side activation failure)
  - A2: goal_id batch backfill & summary recomputation (4 SAT goals, 1 executed)
  - A3: Unified runtime_states snapshot passing & identity checks in solve_paths.py
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_M2_DIR = Path(__file__).resolve().parents[1]
if str(_M2_DIR) not in sys.path:
    sys.path.insert(0, str(_M2_DIR))

import solve_paths
from solver.contracts import dump_json, sha256_file, sha256_json, validate_test_goals
from solver.harness_verifier import (
    backfill_verifications,
    evaluate_replay_verification,
    select_representative_goal_ids,
    verify_goal_on_jars,
    verify_test_goals_on_harness,
    verify_test_goals_on_jars,
)
from solver.joint_solver import compare_observed_effects, compute_summary


def _make_run(
    *,
    reqs: int = 1,
    plan_action: str = "withhold(1000)",
    logical: str = "L1",
    attempt: int = 1,
    outcome: str | None = "PASS",
    reason: str | None = "ok",
    detail: str | None = None,
    recover_decisions: list[str] | None = None,
    followup_decisions: list[str] | None = None,
    auth_called: list[str] | None = None,
    agent_events: list[dict] | None = None,
    server_events: list[dict] | None = None,
) -> dict:
    if server_events is None:
        server_events = []
        for idx in range(1, reqs + 1):
            ev = {"ev": "request", "logical": logical, "attempt": idx}
            if idx == attempt:
                ev["plan_action"] = plan_action
            else:
                ev["plan_action"] = "normal(200)"
            server_events.append(ev)

    if agent_events is None:
        agent_events = []
        for d in recover_decisions or []:
            agent_events.append({"ev": "RECOVER_RESULT", "logical": logical, "detail": d})
        for d in followup_decisions or []:
            agent_events.append({"ev": "FOLLOWUP_RESULT", "logical": logical, "detail": d})
        for a in auth_called or []:
            agent_events.append({"ev": "AUTH_CALLED", "logical": logical, "detail": a})

    return {
        "env_error": None,
        "client": {"outcome": outcome, "reason": reason, "detail": detail},
        "server_events": server_events,
        "agent_events": agent_events,
    }


def _make_retry_goal(
    goal_id: str,
    *,
    old_val: int,
    new_val: int,
    unit: str = "additional_sends",
    attempt: int = 1,
) -> dict:
    return {
        "goal_id": goal_id,
        "old_path_id": f"old_{goal_id}",
        "new_path_id": f"new_{goal_id}",
        "observed_difference": {
            "category": "RETRY_COUNT",
            "target": "server_requests",
            "logical": "L1",
            "unit": unit,
            "old_value": old_val,
            "new_value": new_val,
            "description": f"SEND_REQUEST ({unit}) differs: old={old_val} vs new={new_val}",
        },
        "solver_status": "SAT",
        "generation_source": "JOINT_SMT",
        "fault_category": "NETWORK_FAULT",
        "shared_inputs": {},
        "setup_hints": [],
        "injection_point": {"logical": "L1", "attempt": attempt, "boundary": "after_request_body_read"},
        "fault_plan": {"fault_type": "withhold_response", "delay_ms": 1000, "max_activations": 1, "subsequent_response": 200},
        "cutoffs": [],
    }


class TestAB1StructuredObservedDifference(unittest.TestCase):
    def test_recovery_local_send_uses_additional_sends(self) -> None:
        diff = compare_observed_effects(
            [],
            [{"kind": "SEND_REQUEST", "logical": "L1", "attempt": 2, "method": "POST"}],
        )
        self.assertIsNotNone(diff)
        assert diff is not None
        self.assertEqual(diff["category"], "RETRY_COUNT")
        self.assertEqual(diff["target"], "server_requests")
        self.assertEqual(diff["unit"], "additional_sends")
        self.assertEqual(diff["old_value"], 0)
        self.assertEqual(diff["new_value"], 1)

    def test_full_flow_send_uses_total_sends(self) -> None:
        diff = compare_observed_effects(
            [{"kind": "SEND_REQUEST", "attempt": 1, "method": "POST"}],
            [
                {"kind": "SEND_REQUEST", "attempt": 1, "method": "POST"},
                {"kind": "SEND_REQUEST", "attempt": 2, "method": "POST"},
            ],
        )
        self.assertIsNotNone(diff)
        assert diff is not None
        self.assertEqual(diff["category"], "RETRY_COUNT")
        self.assertEqual(diff["unit"], "total_sends")
        self.assertEqual(diff["old_value"], 1)
        self.assertEqual(diff["new_value"], 2)

    def test_authenticator_choice_structured(self) -> None:
        diff = compare_observed_effects(
            [{"kind": "CALL_AUTHENTICATOR", "target": "proxy"}],
            [{"kind": "CALL_AUTHENTICATOR", "target": "origin"}],
        )
        self.assertIsNotNone(diff)
        assert diff is not None
        self.assertEqual(diff["category"], "AUTHENTICATOR_CHOICE")
        self.assertEqual(diff["target"], "authenticator")
        self.assertEqual(diff["unit"], "authenticator_sequence")
        self.assertEqual(diff["old_value"], ["proxy"])
        self.assertEqual(diff["new_value"], ["origin"])


class TestA1DirectionalReplayVerification(unittest.TestCase):
    def test_retry_count_additional_sends_exact_and_reversed(self) -> None:
        goal_intro = _make_retry_goal("G1", old_val=0, new_val=1, unit="additional_sends", attempt=1)
        old_run = _make_run(reqs=1, outcome="PASS", reason="read_timeout_surfaced_no_resend")
        new_run = _make_run(reqs=2, outcome="FAIL", reason="request_resent_after_read_timeout")

        # Forward prediction (0 -> 1 additional => 1 -> 2 total): MATCH
        ver_ok = evaluate_replay_verification(
            goal_intro, old_run, new_run, replay_case="C1", old_label="old", new_label="new"
        )
        self.assertTrue(ver_ok["injection_activated"])
        self.assertTrue(ver_ok["observed_diff_matched"])
        self.assertFalse(ver_ok["no_observable_diff"])
        self.assertIsNone(ver_ok["failure_reason"])

        # Reversed prediction (1 -> 0 additional => 2 -> 1 total) against 1 -> 2 actual: DIRECTION_MISMATCH
        goal_fix = _make_retry_goal("G2", old_val=1, new_val=0, unit="additional_sends", attempt=1)
        ver_rev = evaluate_replay_verification(
            goal_fix, old_run, new_run, replay_case="C1", old_label="old", new_label="new"
        )
        self.assertTrue(ver_rev["injection_activated"])
        self.assertFalse(ver_rev["observed_diff_matched"])
        self.assertEqual(ver_rev["failure_reason"], "DIRECTION_MISMATCH")

        # Fix prediction (1 -> 0) against 2 -> 1 actual: MATCH
        ver_fix_ok = evaluate_replay_verification(
            goal_fix, new_run, old_run, replay_case="C1", old_label="3.2.0", new_label="3.3.0"
        )
        self.assertTrue(ver_fix_ok["observed_diff_matched"])
        self.assertIsNone(ver_fix_ok["failure_reason"])

    def test_407_authenticator_choice_requires_auth_events_and_direction(self) -> None:
        goal_407 = {
            "goal_id": "G407",
            "observed_difference": {
                "category": "AUTHENTICATOR_CHOICE",
                "target": "authenticator",
                "unit": "authenticator_sequence",
                "old_value": ["proxy"],
                "new_value": ["origin"],
                "description": "proxy -> origin",
            },
            "injection_point": {"logical": "L1", "attempt": 1, "boundary": "request_received"},
            "fault_plan": {"fault_type": "reply_status", "status": 407, "max_activations": 1},
        }
        old_proxy = _make_run(reqs=2, plan_action="status(407)", auth_called=["proxy"])
        new_origin = _make_run(reqs=1, plan_action="status(407)", auth_called=["origin"])

        # Exact proxy -> origin: MATCH
        v_ok = evaluate_replay_verification(
            goal_407, old_proxy, new_origin, replay_case="C4", old_label="2.7.5", new_label="3.2.0"
        )
        self.assertTrue(v_ok["observed_diff_matched"])
        self.assertIsNone(v_ok["failure_reason"])

        # Reversed origin -> proxy: DIRECTION_MISMATCH
        v_rev = evaluate_replay_verification(
            goal_407, new_origin, old_proxy, replay_case="C4", old_label="3.2.0", new_label="2.7.5"
        )
        self.assertFalse(v_rev["observed_diff_matched"])
        self.assertEqual(v_rev["failure_reason"], "DIRECTION_MISMATCH")

        # Request count differs (1 vs 2) but NO auth_called events -> INSUFFICIENT_OBSERVATION
        old_no_auth = _make_run(reqs=2, plan_action="status(407)", auth_called=[])
        new_no_auth = _make_run(reqs=1, plan_action="status(407)", auth_called=[])
        v_insuff = evaluate_replay_verification(
            goal_407, old_no_auth, new_no_auth, replay_case="C4", old_label="2.7.5", new_label="3.2.0"
        )
        self.assertTrue(v_insuff["injection_activated"])
        self.assertFalse(v_insuff["observed_diff_matched"])
        self.assertEqual(v_insuff["failure_reason"], "INSUFFICIENT_OBSERVATION")

    def test_internal_events_only_diff_never_matches(self) -> None:
        goal = _make_retry_goal("G_INT", old_val=1, new_val=2, unit="total_sends")
        old_run = _make_run(reqs=1, recover_decisions=["null"], followup_decisions=[])
        new_run = _make_run(reqs=1, recover_decisions=["non-null"], followup_decisions=["null"])
        ver = evaluate_replay_verification(
            goal, old_run, new_run, replay_case="C1", old_label="old", new_label="new"
        )
        self.assertTrue(ver["injection_activated"])
        self.assertTrue(ver["no_observable_diff"])
        self.assertFalse(ver["observed_diff_matched"])
        self.assertEqual(ver["failure_reason"], "MODEL_MISMATCH")

    def test_c2_control_activated_and_no_observable_diff(self) -> None:
        goal_c2 = {
            "goal_id": "G_C2",
            "observed_difference": {
                "category": "RETRY_COUNT",
                "target": "server_requests",
                "unit": "total_sends",
                "old_value": 1,
                "new_value": 2,
                "description": "predicted diff on C2",
            },
            "injection_point": {"logical": "L1", "attempt": 1, "boundary": "during_connect"},
            "fault_plan": {"fault_type": "close_connection", "max_activations": 1},
        }
        c2_agent = [
            {"ev": "CONNECT", "logical": "L1", "attempt": 1},
            {"ev": "RECOVER_EXCEPTION", "logical": "L1", "attempt": 1},
            {"ev": "RECOVER_RESULT", "logical": "L1", "detail": "non-null"},
        ]
        c2_run = _make_run(
            reqs=1,
            plan_action="normal(200)",
            outcome="PASS",
            reason="alternate_route_used_and_succeeded",
            agent_events=c2_agent,
        )
        ver = evaluate_replay_verification(
            goal_c2, c2_run, copy.deepcopy(c2_run), replay_case="C2", old_label="2.7.5", new_label="3.2.0"
        )
        self.assertTrue(ver["injection_activated"])
        self.assertTrue(ver["no_observable_diff"])
        self.assertFalse(ver["observed_diff_matched"])
        self.assertEqual(ver["failure_reason"], "MODEL_MISMATCH")

    def test_missing_observation_for_uninstrumented_category(self) -> None:
        goal_res = {
            "goal_id": "G_RES",
            "observed_difference": {
                "category": "RESOURCE_RELEASE",
                "target": "resource_op",
                "unit": "resource_actions",
                "old_value": ["close_socket"],
                "new_value": ["return_to_pool"],
                "description": "resource op differs",
            },
            "injection_point": {"logical": "L1", "attempt": 1, "boundary": "after_request_body_read"},
            "fault_plan": {"fault_type": "withhold_response", "delay_ms": 1000, "max_activations": 1},
        }
        old_run = _make_run(reqs=1)
        new_run = _make_run(reqs=2)
        ver = evaluate_replay_verification(
            goal_res, old_run, new_run, replay_case="C1", old_label="old", new_label="new"
        )
        self.assertTrue(ver["injection_activated"])
        self.assertFalse(ver["observed_diff_matched"])
        self.assertEqual(ver["failure_reason"], "INSUFFICIENT_OBSERVATION")

    def test_single_side_not_activated_rejected(self) -> None:
        goal = _make_retry_goal("G_ACT", old_val=0, new_val=1, unit="additional_sends")
        old_run = _make_run(reqs=1, plan_action="withhold(1000)")
        new_run = _make_run(reqs=2, plan_action="normal(200)")
        ver = evaluate_replay_verification(
            goal, old_run, new_run, replay_case="C1", old_label="old", new_label="new"
        )
        self.assertFalse(ver["injection_activated"])
        self.assertTrue(ver["old_injection_activated"])
        self.assertFalse(ver["new_injection_activated"])
        self.assertFalse(ver["observed_diff_matched"])
        self.assertEqual(ver["failure_reason"], "INJECTION_NOT_ACTIVATED")

    def test_commit_jar_entrypoint_enforces_direction(self) -> None:
        goal_intro = _make_retry_goal("G_JAR_1", old_val=0, new_val=1, unit="additional_sends")
        goal_rev = _make_retry_goal("G_JAR_2", old_val=1, new_val=0, unit="additional_sends")
        old_run = _make_run(reqs=1, plan_action="withhold(1000)")
        new_run = _make_run(reqs=2, plan_action="withhold(1000)")

        with mock.patch("solver.harness_verifier._run_jar_once", side_effect=[old_run, new_run, old_run, new_run]):
            v_ok = verify_goal_on_jars(
                goal_intro,
                old_jar=Path("old.jar"),
                new_jar=Path("new.jar"),
                old_hooks=Path("old.hooks"),
                new_hooks=Path("new.hooks"),
                okio_jar=Path("okio.jar"),
            )
            v_rev = verify_goal_on_jars(
                goal_rev,
                old_jar=Path("old.jar"),
                new_jar=Path("new.jar"),
                old_hooks=Path("old.hooks"),
                new_hooks=Path("new.hooks"),
                okio_jar=Path("okio.jar"),
            )

        self.assertTrue(v_ok["observed_diff_matched"])
        self.assertIsNone(v_ok["failure_reason"])
        self.assertFalse(v_rev["observed_diff_matched"])
        self.assertEqual(v_rev["failure_reason"], "DIRECTION_MISMATCH")


class TestA2GoalBackfillAndSummary(unittest.TestCase):
    def _build_four_sat_doc(self) -> dict:
        goals = [
            _make_retry_goal(f"G000{i}", old_val=0, new_val=1, unit="additional_sends")
            for i in range(1, 5)
        ]
        return {
            "schema_version": 1,
            "old_version": {"commit_sha": "old"},
            "new_version": {"commit_sha": "new"},
            "bounds": {"max_sends": 3, "max_call_depth": 4, "max_paths_per_anchor": 8, "smt_timeout_ms": 2000},
            "goals": goals,
            "summary": compute_summary(goals),
            "diagnostics": [],
        }

    def test_four_sat_execute_one_representative_backfill(self) -> None:
        doc = self._build_four_sat_doc()
        self.assertEqual(doc["summary"]["sat_count"], 4)
        self.assertEqual(doc["summary"]["sat_executed_count"], 0)
        self.assertEqual(doc["summary"]["sat_unexecuted_count"], 4)
        self.assertIsNone(doc["summary"]["sat_execution_failed_rate"])

        rep_ids = select_representative_goal_ids(doc["goals"], only_sat=True)
        self.assertEqual(rep_ids, ["G0001"])

        old_run = _make_run(reqs=1, plan_action="withhold(1000)")
        new_run = _make_run(reqs=2, plan_action="withhold(1000)")
        with mock.patch("solver.harness_verifier._run_harness_once", side_effect=[old_run, new_run]):
            verify_test_goals_on_harness(
                doc,
                case="C1",
                old_version="2.7.5",
                new_version="3.2.0",
                deduplicate_plans=True,
            )

        self.assertEqual(validate_test_goals(doc), [])
        self.assertEqual(doc["summary"]["sat_count"], 4)
        self.assertEqual(doc["summary"]["sat_executed_count"], 1)
        self.assertEqual(doc["summary"]["sat_unexecuted_count"], 3)
        self.assertEqual(doc["summary"]["sat_execution_failed_count"], 0)
        self.assertEqual(doc["summary"]["sat_execution_failed_rate"], 0.0)
        self.assertEqual(doc["summary"]["executed_goal_ids"], ["G0001"])
        self.assertIn("verification", doc["goals"][0])
        self.assertTrue(doc["goals"][0]["verification"]["executed"])
        for g in doc["goals"][1:]:
            self.assertNotIn("verification", g)

    def test_four_sat_jar_batch_backfill_with_failure_attribution(self) -> None:
        doc = self._build_four_sat_doc()
        old_run = _make_run(reqs=2, plan_action="withhold(1000)")
        new_run = _make_run(reqs=1, plan_action="withhold(1000)")
        with mock.patch("solver.harness_verifier._run_jar_once", side_effect=[old_run, new_run]):
            verify_test_goals_on_jars(
                doc,
                old_jar=Path("old.jar"),
                new_jar=Path("new.jar"),
                old_hooks=Path("old.hooks"),
                new_hooks=Path("new.hooks"),
                okio_jar=Path("okio.jar"),
                goal_ids=["G0002"],
            )

        self.assertEqual(doc["summary"]["sat_executed_count"], 1)
        self.assertEqual(doc["summary"]["sat_unexecuted_count"], 3)
        self.assertEqual(doc["summary"]["sat_execution_failed_count"], 1)
        self.assertEqual(doc["summary"]["sat_execution_failed_rate"], 1.0)
        self.assertEqual(doc["summary"]["failure_attribution_counts"], {"DIRECTION_MISMATCH": 1})
        self.assertEqual(doc["summary"]["failure_attribution_goal_ids"], {"DIRECTION_MISMATCH": ["G0002"]})
        self.assertNotIn("verification", doc["goals"][0])
        self.assertIn("verification", doc["goals"][1])
        self.assertNotIn("verification", doc["goals"][2])
        self.assertNotIn("verification", doc["goals"][3])

    def test_backfill_rejects_unknown_goal_id(self) -> None:
        doc = self._build_four_sat_doc()
        with self.assertRaises(KeyError):
            backfill_verifications(doc, {"G9999": {"executed": True}})


class TestA3UnifiedSnapshotPassing(unittest.TestCase):
    def _sample_runtime_states(self, old_sha: str = "sha-old", new_sha: str = "sha-new") -> dict:
        return {
            "schema_version": 1,
            "source": "AGENT_CAPTURE",
            "old_version": {"commit_sha": "c-old", "jar_sha256": old_sha},
            "new_version": {"commit_sha": "c-new", "jar_sha256": new_sha},
            "seed_test_id": "test:seed",
            "states": [],
            "diagnostics": [],
        }

    def _sample_m1(self, old_sha: str = "sha-old", new_sha: str = "sha-new") -> dict:
        return {
            "schema_version": 1,
            "status": "OK",
            "old_version": {"commit_sha": "c-old", "jar_sha256": old_sha},
            "new_version": {"commit_sha": "c-new", "jar_sha256": new_sha},
            "diagnostics": [],
        }

    def _run_with_fake_extractor(self, argv: list[str], captured_rt: dict | None = None) -> tuple[int, list[str], dict]:
        seen_cmd: list[str] = []

        def fake_subprocess_run(cmd: list[str], check: bool = True) -> None:
            seen_cmd.extend(cmd)
            out_idx = cmd.index("--out") + 1
            out_path = Path(cmd[out_idx])
            rt_sha = None
            if "--runtime-states" in cmd:
                rt_file = Path(cmd[cmd.index("--runtime-states") + 1])
                rt_sha = sha256_file(rt_file)
            ps = {
                "schema_version": 1,
                "old_version": {"commit_sha": "c-old", "jar_sha256": "sha-old"},
                "new_version": {"commit_sha": "c-new", "jar_sha256": "sha-new"},
                "runtime_states_sha256": rt_sha,
                "bounds": {"max_sends": 3, "max_call_depth": 4, "max_paths_per_anchor": 8, "smt_timeout_ms": 2000},
                "sides": {"old": {"anchors": []}, "new": {"anchors": []}},
                "diagnostics": [],
            }
            dump_json(out_path, ps)

        with mock.patch.object(solve_paths, "capture_runtime_states", return_value=captured_rt):
            with mock.patch.object(solve_paths.subprocess, "run", side_effect=fake_subprocess_run):
                rc = solve_paths.main(argv)

        out_file = Path(argv[argv.index("--out") + 1])
        doc = json.loads(out_file.read_text(encoding="utf-8")) if out_file.is_file() else {}
        return rc, seen_cmd, doc

    def test_three_snapshot_modes_pass_identical_file_to_extractor_and_solver(self) -> None:
        rt = self._sample_runtime_states()
        m1 = self._sample_m1()
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            m1_path = base / "program_analysis.json"
            dump_json(m1_path, m1)

            # Mode 1: only --capture-case (no --capture-out)
            out1 = base / "m1" / "test_goals.json"
            rc1, cmd1, doc1 = self._run_with_fake_extractor(
                ["--program-analysis", str(m1_path), "--capture-case", "C1", "--out", str(out1)],
                captured_rt=rt,
            )
            self.assertEqual(rc1, 0)
            self.assertIn("--runtime-states", cmd1)
            passed_rt1 = Path(cmd1[cmd1.index("--runtime-states") + 1])
            self.assertTrue(passed_rt1.is_file())
            self.assertEqual(doc1["runtime_states_sha256"], sha256_json(json.loads(passed_rt1.read_text(encoding="utf-8"))))

            # Mode 2: --capture-case + --capture-out
            out2 = base / "m2" / "test_goals.json"
            cap_out = base / "m2" / "my_capture.json"
            rc2, cmd2, doc2 = self._run_with_fake_extractor(
                [
                    "--program-analysis", str(m1_path),
                    "--capture-case", "C1",
                    "--capture-out", str(cap_out),
                    "--out", str(out2),
                ],
                captured_rt=rt,
            )
            self.assertEqual(rc2, 0)
            passed_rt2 = Path(cmd2[cmd2.index("--runtime-states") + 1])
            self.assertEqual(passed_rt2.resolve(), cap_out.resolve())
            self.assertEqual(doc2["runtime_states_sha256"], sha256_json(rt))

            # Mode 3: existing --runtime-states
            existing_rt = base / "existing_rt.json"
            dump_json(existing_rt, rt)
            out3 = base / "m3" / "test_goals.json"
            rc3, cmd3, doc3 = self._run_with_fake_extractor(
                ["--program-analysis", str(m1_path), "--runtime-states", str(existing_rt), "--out", str(out3)],
            )
            self.assertEqual(rc3, 0)
            passed_rt3 = Path(cmd3[cmd3.index("--runtime-states") + 1])
            self.assertEqual(passed_rt3.resolve(), existing_rt.resolve())
            self.assertEqual(doc3["runtime_states_sha256"], sha256_json(rt))

    def test_rejects_conflicting_snapshot_sources_and_mismatched_identities(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            m1_path = base / "m1.json"
            rt_path = base / "rt.json"
            out_path = base / "out.json"
            dump_json(m1_path, self._sample_m1(old_sha="sha-old", new_sha="sha-new"))
            dump_json(rt_path, self._sample_runtime_states(old_sha="sha-old", new_sha="sha-new"))

            # Conflict: both --capture-case and --runtime-states
            rc_conflict = solve_paths.main(
                [
                    "--program-analysis", str(m1_path),
                    "--capture-case", "C1",
                    "--runtime-states", str(rt_path),
                    "--out", str(out_path),
                ]
            )
            self.assertEqual(rc_conflict, 2)

            # --capture-out without --capture-case
            rc_capout = solve_paths.main(
                [
                    "--program-analysis", str(m1_path),
                    "--capture-out", str(base / "cap.json"),
                    "--out", str(out_path),
                ]
            )
            self.assertEqual(rc_capout, 2)

            # Version / jar hash mismatch between runtime_states and program_analysis
            bad_rt = base / "bad_rt.json"
            dump_json(bad_rt, self._sample_runtime_states(old_sha="DIFFERENT", new_sha="sha-new"))
            rc_mismatch = solve_paths.main(
                [
                    "--program-analysis", str(m1_path),
                    "--runtime-states", str(bad_rt),
                    "--out", str(out_path),
                ]
            )
            self.assertEqual(rc_mismatch, 2)

            # Explicit --old-jar hash mismatch
            fake_jar = base / "fake_old.jar"
            fake_jar.write_bytes(b"not-matching-jar-bytes")
            rc_jar = solve_paths.main(
                [
                    "--program-analysis", str(m1_path),
                    "--runtime-states", str(rt_path),
                    "--old-jar", str(fake_jar),
                    "--out", str(out_path),
                ]
            )
            self.assertEqual(rc_jar, 2)


if __name__ == "__main__":
    unittest.main()
