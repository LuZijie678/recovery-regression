"""AB1 contract regressions using solver-produced goals and controlled traces."""

import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

M2 = Path(__file__).resolve().parents[1]
if str(M2) not in sys.path:
    sys.path.insert(0, str(M2))

from solver.contracts import load_json_auto, validate_test_goals
from solver.harness_verifier import (
    evaluate_replay_verification, verify_goal_on_harness, verify_goal_on_jars,
)
from solver.joint_solver import solve_path_summaries


def trace(count, logical="L1", auth=None):
    action = "status(407)" if auth else "withhold(1000)"
    return {
        "server_events": [
            {"ev": "request", "logical": logical, "attempt": i,
             "plan_action": action if i == 1 else "normal(200)"}
            for i in range(1, count + 1)
        ],
        "agent_events": [
            {"ev": "AUTH_CALLED", "logical": logical, "detail": auth}
        ] if auth else [],
    }


def replay(goal, old, new):
    return evaluate_replay_verification(
        goal, old, new, replay_case="AB1", old_label="old", new_label="new"
    )


class TestAB1Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = solve_path_summaries(
            load_json_auto(M2 / "fixtures/path_summaries_min.json"),
            load_json_auto(M2 / "fixtures/runtime_states_min.json"),
        )

    def setUp(self):
        self.doc = copy.deepcopy(self.fixture)
        self.goals = self.doc["goals"]
        self.retry = next(g for g in self.goals if g["old_path_id"] == "old_c1_no_retry")
        self.auth = next(g for g in self.goals if g["old_path_id"] == "old_407_proxy_auth")

    def assert_rejected(self, goal, field, old, new):
        errors = validate_test_goals(self.doc)
        self.assertTrue(any(field in e for e in errors), errors)
        result = replay(goal, old, new)
        self.assertTrue(result["injection_activated"])
        self.assertFalse(result["observed_diff_matched"])
        self.assertEqual(result["failure_reason"], "MODEL_MISMATCH")
        self.assertIn(field, str(result["comparison"]["errors"]))

    def test_wrong_retry_target(self):
        self.retry["observed_difference"]["target"] = "authenticator"
        self.assert_rejected(self.retry, "target", trace(1), trace(2))

    def test_wrong_retry_unit_cannot_default_to_total_sends(self):
        self.retry["observed_difference"]["unit"] = "authenticator_sequence"
        self.assert_rejected(self.retry, "unit", trace(1), trace(2))

    def test_observed_logical_must_agree_with_injection(self):
        self.retry["observed_difference"]["logical"] = "L2"
        self.assert_rejected(self.retry, "logical", trace(1), trace(2))

    def test_missing_logical_inherits_non_default_request(self):
        self.retry["observed_difference"].pop("logical")
        self.retry["injection_point"]["logical"] = "L2"
        old, new = trace(1, "L2"), trace(2, "L2")
        old["server_events"].extend(trace(3)["server_events"])
        self.assertEqual(validate_test_goals(self.doc), [])
        self.assertTrue(replay(self.retry, old, new)["observed_diff_matched"])

    def test_authenticator_sequence_and_request_are_checked(self):
        old, new = trace(2, auth="proxy"), trace(1, auth="origin")
        self.assertTrue(replay(self.auth, old, new)["observed_diff_matched"])
        od = self.auth["observed_difference"]
        for field, value in (("target", "server_requests"), ("unit", "total_sends"),
                             ("logical", "L2"), ("old_value", [None])):
            with self.subTest(field=field):
                with patch.dict(od, {field: value}):
                    self.assert_rejected(self.auth, field, old, new)

    def test_malformed_values_are_rejected_without_coercion(self):
        od = self.retry["observed_difference"]
        for field, value in (("category", []), ("unit", {}), ("logical", None),
                             ("old_value", -1), ("old_value", True), ("new_value", "2")):
            with self.subTest(field=field, value=value):
                with patch.dict(od, {field: value}):
                    self.assert_rejected(self.retry, field, trace(1), trace(2))

    def test_missing_prediction_never_matches(self):
        self.retry.pop("observed_difference")
        self.assertTrue(validate_test_goals(self.doc))
        self.assertFalse(replay(self.retry, trace(1), trace(2))["observed_diff_matched"])

    def test_invalid_coordinate_does_not_launch_harness(self):
        for override in ({"logical": ""}, {"attempt": 0}, {"attempt": True}, {"attempt": "1"}):
            with self.subTest(override=override), patch.dict(self.retry["injection_point"], override):
                self.assertTrue(validate_test_goals(self.doc))
                with patch("solver.harness_verifier._run_harness_once") as run:
                    result = verify_goal_on_harness(self.retry, "C1", "2.7.5", "3.2.0")
                    run.assert_not_called()
                self.assertFalse(result["executed"])
                self.assertEqual(result["failure_reason"], "NO_EXECUTABLE_FAULT_PLAN")

    def test_missing_one_407_observation_is_inconclusive(self):
        old, new = trace(2, auth="proxy"), trace(1, auth="origin")
        for events in (None, [], [{"ev": "AUTH_CALLED", "logical": "L1"}]):
            with self.subTest(events=events):
                old["agent_events"] = events
                result = replay(self.auth, old, new)
                self.assertTrue(result["injection_activated"])
                self.assertIsNone(result["no_observable_diff"])
                self.assertFalse(result["observed_diff_matched"])
                self.assertEqual(result["failure_reason"], "INSUFFICIENT_OBSERVATION")

    def test_wrong_fallback_status_cannot_turn_a_probe_into_a_sat_match(self):
        self.retry["observed_difference"] = next(
            g["observed_difference"] for g in self.goals if g["generation_source"] == "FALLBACK_ENUM"
        )
        self.retry["generation_source"] = "FALLBACK_ENUM"
        self.assert_rejected(self.retry, "solver_status", trace(1), trace(2))

    def test_release_and_jar_entrypoints_reject_bad_target(self):
        self.retry["observed_difference"]["target"] = "authenticator"
        with patch("solver.harness_verifier._run_harness_once", side_effect=[trace(1), trace(2)]):
            release = verify_goal_on_harness(self.retry, "C1", "2.7.5", "3.2.0")
        with patch("solver.harness_verifier._run_jar_once", side_effect=[trace(1), trace(2)]):
            jar = verify_goal_on_jars(self.retry, old_jar=Path("old"), new_jar=Path("new"),
                                      old_hooks=Path("a"), new_hooks=Path("b"), okio_jar=Path("c"))
        for result in (release, jar):
            self.assertFalse(result["observed_diff_matched"])
            self.assertEqual(result["failure_reason"], "MODEL_MISMATCH")

    def test_no_correspondence_is_not_unsat_or_a_plan(self):
        goal = next(g for g in self.goals if g.get("no_correspondence"))
        self.assertEqual(validate_test_goals(self.doc), [])
        for change in ({"solver_status": "UNSAT"}, {"no_correspondence": False},
                       {"fault_plan": self.retry["fault_plan"]},
                       {"injection_point": self.retry["injection_point"]}):
            with self.subTest(change=change), patch.dict(goal, change):
                self.assertTrue(validate_test_goals(self.doc))

    def test_fallback_is_an_unpredicted_not_solved_probe(self):
        goal = next(g for g in self.goals if g["generation_source"] == "FALLBACK_ENUM")
        for change in ({"solver_status": "SAT"}, {"no_correspondence": True},
                       {"observed_difference": self.retry["observed_difference"]}):
            with self.subTest(change=change), patch.dict(goal, change):
                self.assertTrue(validate_test_goals(self.doc))
        goal["observed_difference"]["new_value"] = 2
        self.assertTrue(validate_test_goals(self.doc))

    def test_missing_connect_observations_do_not_prove_zero_requests(self):
        self.retry["injection_point"]["boundary"] = "during_connect"
        self.retry["fault_plan"] = {"fault_type": "close_connection"}
        self.retry["observed_difference"].update(old_value=0, new_value=1)
        old, new = trace(0), trace(1)
        for run in (old, new):
            run["agent_events"] = [
                {"ev": ev, "logical": "L1", "attempt": 1}
                for ev in ("CONNECT", "RECOVER_EXCEPTION")
            ]
        for missing in (None, []):
            old["server_events"] = missing
            result = replay(self.retry, old, new)
            self.assertTrue(result["injection_activated"])
            self.assertFalse(result["observed_diff_matched"])
            self.assertIsNone(result["no_observable_diff"])
            self.assertEqual(result["failure_reason"], "INSUFFICIENT_OBSERVATION")
