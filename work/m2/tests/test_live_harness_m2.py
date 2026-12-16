"""Live Harness integration tests for M2 StageAgent state capture and replay verification."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_M2_DIR = Path(__file__).resolve().parents[1]
if str(_M2_DIR) not in sys.path:
    sys.path.insert(0, str(_M2_DIR))

from solver.contracts import load_json_auto, validate_runtime_states, validate_test_goals
from solver.harness_verifier import verify_goal_on_harness, verify_test_goals_on_harness
from solver.joint_solver import solve_path_summaries
from solver.state_capture import HARNESS_DIR, capture_runtime_states


class TestLiveHarnessM2(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not (HARNESS_DIR / "build" / "agent.jar").is_file():
            raise unittest.SkipTest("Harness agent.jar not built")

    def test_live_state_capture_c1_275_vs_320(self) -> None:
        rt = capture_runtime_states("C1", "2.7.5", "3.2.0", mode="normal")
        self.assertEqual(validate_runtime_states(rt), [])
        self.assertEqual(rt["source"], "AGENT_CAPTURE")

        # Verify zero STATE_HOOK_MISSING diagnostics
        missing = [d for d in rt["diagnostics"] if d.get("code") == "STATE_HOOK_MISSING"]
        self.assertEqual(missing, [], f"Unexpected missing state hooks: {missing}")

        old_l1 = [s for s in rt["states"] if s["side"] == "OLD" and s["logical"] == "L1" and s["stage"] == "SEND_REQ"]
        new_l1 = [s for s in rt["states"] if s["side"] == "NEW" and s["logical"] == "L1" and s["stage"] == "SEND_REQ"]
        self.assertTrue(old_l1, "Missing OLD L1 SEND_REQ state snapshot")
        self.assertTrue(new_l1, "Missing NEW L1 SEND_REQ state snapshot")

        old_fields = {b["field_name"]: b for b in old_l1[0]["bindings"]}
        new_fields = {b["field_name"]: b for b in new_l1[0]["bindings"]}
        self.assertEqual(old_fields["client.retryOnConnectionFailure"]["value"], True)
        self.assertEqual(new_fields["client.retryOnConnectionFailure"]["value"], True)
        self.assertEqual(old_fields["client.readTimeout"]["value"], 250)
        self.assertEqual(new_fields["client.readTimeout"]["value"], 250)
        self.assertEqual(old_fields["userRequest.method"]["value"], "POST")
        self.assertEqual(new_fields["userRequest.method"]["value"], "POST")
        # Ensure per-run object_id is used (never raw memory address)
        self.assertTrue(str(old_fields["streamAllocation"].get("object_id", "")).startswith("obj-"))

    def test_live_harness_replay_c1_and_c3(self) -> None:
        fixtures = _M2_DIR / "fixtures"
        path_sums = load_json_auto(fixtures / "path_summaries_min.json")
        rt_states = capture_runtime_states("C1", "2.7.5", "3.2.0", mode="normal")
        goals_doc = solve_path_summaries(path_sums, rt_states, enable_fallback_enum=False)

        # Verify C1 goal on C1 harness (2.7.5 vs 3.2.0): 2.7.5 fails on timeout, 3.2.0 retries POST -> diff matched!
        c1_goal = next(g for g in goals_doc["goals"] if g["old_path_id"] == "old_c1_no_retry")
        verif_c1 = verify_goal_on_harness(c1_goal, "C1", "2.7.5", "3.2.0")
        self.assertTrue(verif_c1["executed"])
        self.assertTrue(verif_c1["injection_activated"])
        self.assertTrue(verif_c1["observed_diff_matched"])
        self.assertIsNone(verif_c1["failure_reason"])

        # Verify C3 goal on C3 harness (2.7.5 vs 3.2.0): 2.7.5 returns 408, 3.2.0 retries POST -> diff matched!
        c3_goal = next(g for g in goals_doc["goals"] if g["old_path_id"] == "old_408_no_retry")
        verif_c3 = verify_goal_on_harness(c3_goal, "C3", "2.7.5", "3.2.0")
        self.assertTrue(verif_c3["executed"])
        self.assertTrue(verif_c3["injection_activated"])
        self.assertTrue(verif_c3["observed_diff_matched"])
        self.assertIsNone(verif_c3["failure_reason"])

        # Verify a deliberate MODEL_MISMATCH (3.2.0 vs 3.2.0 same version -> no observable diff!)
        mismatch_doc = {
            **goals_doc,
            "goals": [dict(c3_goal)],
        }
        verify_test_goals_on_harness(mismatch_doc, case="C3", old_version="3.2.0", new_version="3.2.0")
        self.assertEqual(validate_test_goals(mismatch_doc), [])
        self.assertEqual(mismatch_doc["goals"][0]["verification"]["failure_reason"], "MODEL_MISMATCH")
        self.assertEqual(mismatch_doc["summary"]["sat_executed_count"], 1)
        self.assertEqual(mismatch_doc["summary"]["sat_execution_failed_count"], 1)
        self.assertEqual(mismatch_doc["summary"]["sat_execution_failed_rate"], 1.0)

    def test_live_state_capture_and_replay_320_vs_330_fix(self) -> None:
        rt = capture_runtime_states("C1", "3.2.0", "3.3.0", mode="normal")
        self.assertEqual(validate_runtime_states(rt), [])
        missing = [d for d in rt["diagnostics"] if d.get("code") == "STATE_HOOK_MISSING"]
        self.assertEqual(missing, [])
        # Verify C1 goal reproduces 3.2.0 (buggy retry) vs 3.3.0 (fixed no-retry)
        fixtures = _M2_DIR / "fixtures"
        path_sums = load_json_auto(fixtures / "path_summaries_min.json")
        goals_doc = solve_path_summaries(path_sums, rt, enable_fallback_enum=False)
        c1_goal = next(g for g in goals_doc["goals"] if g["old_path_id"] == "old_c1_no_retry")
        verif = verify_goal_on_harness(c1_goal, "C1", "3.2.0", "3.3.0")
        self.assertTrue(verif["executed"])
        self.assertTrue(verif["injection_activated"])
        self.assertTrue(verif["observed_diff_matched"])
        self.assertIsNone(verif["failure_reason"])

    def test_live_c4_407_proxy_auth_and_c2_connect(self) -> None:
        rt_c4 = capture_runtime_states("C4", "2.7.5", "3.2.0", mode="normal")
        self.assertEqual(validate_runtime_states(rt_c4), [])
        missing = [d for d in rt_c4["diagnostics"] if d.get("code") == "STATE_HOOK_MISSING"]
        self.assertEqual(missing, [])

        # C4 407 PROTOCOL_CHALLENGE reproduces 2.7.5 (proxy auth) vs 3.2.0 (origin auth bug)
        g_407 = {
            "goal_id": "G_TEST_407",
            "fault_plan": {"fault_type": "reply_status", "status": 407, "max_activations": 1, "subsequent_response": 200},
            "injection_point": {"logical": "L1", "attempt": 1, "boundary": "request_received"},
        }
        v407 = verify_goal_on_harness(g_407, "C4", "2.7.5", "3.2.0")
        self.assertTrue(v407["injection_activated"])
        self.assertTrue(v407["observed_diff_matched"])
        self.assertEqual(v407["old_observable"]["auth_called"], ["proxy"])
        self.assertEqual(v407["new_observable"]["auth_called"], ["origin"])

        # C2 during_connect verifies client-side connect timeout activation
        g_c2 = {
            "goal_id": "G_TEST_C2",
            "fault_plan": {"fault_type": "close_connection", "max_activations": 1, "subsequent_response": 200},
            "injection_point": {"logical": "L1", "attempt": 1, "boundary": "during_connect"},
        }
        v_c2 = verify_goal_on_harness(g_c2, "C2", "2.7.5", "3.2.0")
        self.assertTrue(v_c2["injection_activated"])


if __name__ == "__main__":
    unittest.main()
