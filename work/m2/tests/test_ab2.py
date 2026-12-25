"""AB2 contract tests. Exercise the recorded real 407 on both sides, then break one fact at a time."""
from pathlib import Path
import sys
import unittest

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))

from extract_paths import DEFAULTS, digest, load
from hc5.capture import STREAM, capture
from hc5.live import run
from solver.harness_verifier import evaluate_replay_verification
from solver.joint_solver import compare_observed_effects
from symexec.machine import Machine, State
from symexec.terms import check, const, binary

EVIDENCE = M2.parents[1]/"docs/evidence/m2"
SAMPLE = EVIDENCE/"ab2-sample.json"


class ReplayTests(unittest.TestCase):
    def setUp(self):
        sample = load(SAMPLE)
        self.goal, self.pair = sample["goal"], sample["runs"]
        self.od = self.goal["observed_difference"]

    def replay(self, case="HC5_CONNECT"):
        return evaluate_replay_verification(self.goal, self.pair["old"], self.pair["new"],
                                            replay_case=case, old_label="5.1.2", new_label="5.1.3")

    def event(self, name, side="old"):
        return next(e for e in self.pair[side]["agent_events"] if e["ev"] == name)

    def test_actual_sample(self):
        self.assertEqual(load(EVIDENCE/"ab2.json")["sample_sha256"], digest(SAMPLE))
        result = self.replay()
        self.assertTrue(result["injection_activated"] and result["observed_diff_matched"])
        self.assertFalse(result["no_observable_diff"])
        for side in self.pair:
            trace = result[side+"_observable"]["resource_trace"]
            self.assertEqual(trace["status_reads"], [407, 407])
            self.assertEqual(trace["entity_read_completed"], side == "new")
            self.assertEqual(trace["pool_release_count"], 1)

    def test_reversed_actions(self):
        self.od["old_value"], self.od["new_value"] = self.od["new_value"], self.od["old_value"]
        self.assertEqual(self.replay()["failure_reason"], "DIRECTION_MISMATCH")

    def test_old_fixture_prediction_is_refuted(self):
        self.od["old_value"].append("disconnect_endpoint")
        self.assertEqual(self.replay()["failure_reason"], "MODEL_MISMATCH")

    def test_no_other_harness_gets_credit(self):
        self.assertEqual(self.replay("C4")["failure_reason"], "INSUFFICIENT_OBSERVATION")

    def test_other_attempt_not_activated(self):
        self.pair["old"]["server_events"][0]["attempt"] = 2
        self.assertEqual(self.replay()["failure_reason"], "INJECTION_NOT_ACTIVATED")

    def test_response_not_shared_across_receivers(self):
        self.event("before.getCode")["id"] = "another"
        self.assertEqual(self.replay()["failure_reason"], "INSUFFICIENT_OBSERVATION")

    def test_repeated_status_and_header_must_match(self):
        self.event("getCode")["value"] = 503
        self.assertIsNone(self.replay()["no_observable_diff"])
        self.event("getCode")["value"] = 407
        self.pair["new"]["server_events"][0]["headers"] = {}
        self.assertEqual(self.replay()["failure_reason"], "INSUFFICIENT_OBSERVATION")

    def test_reject_mixed_run_and_request(self):
        for k, v in (("logical", "L0"), ("attempt", True), ("attempt", 2), ("run", "unrelated")):
            with self.subTest(k=k, v=v):
                e = self.event("content.entity")
                before, e[k] = e[k], v
                self.assertEqual(self.replay()["failure_reason"], "INSUFFICIENT_OBSERVATION")
                e[k] = before

    def test_reject_wrong_entity_stream_and_endpoint(self):
        for name in ("before.consume", "before.toString", "content.stream", "stream.close", "pool.release"):
            with self.subTest(name=name):
                e = self.event(name)
                original, e["id"] = e["id"], "another"
                self.assertEqual(self.replay()["failure_reason"], "INSUFFICIENT_OBSERVATION")
                e["id"] = original

    def test_partial_calls_are_not_completions(self):
        for side, name in (("old", "after.consume"), ("new", "after.disconnectEndpoint"),
                           ("new", "endpoint.close"), ("old", "pool.release"), ("new", "after.toString")):
            with self.subTest(name=name):
                events = self.pair[side]["agent_events"]
                i = events.index(self.event(name, side))
                removed = events.pop(i)
                self.assertEqual(self.replay()["failure_reason"], "INSUFFICIENT_OBSERVATION")
                events.insert(i, removed)

    def test_seed_rejects_fault_response(self):
        with self.assertRaises(ValueError):
            capture(self.pair["old"], "old")

    def test_no_arbitrary_headers_or_status(self):
        for status, headers in ((407, {}), (408, {"X": "Y"}), (200, {})):
            with self.assertRaises(ValueError):
                run(None, None, "new", status, headers=headers)


def local(name):
    return dict(k="local", name=name, type="org.apache.hc.core5.http.HttpEntity")


class SymbolicTests(unittest.TestCase):
    def setUp(self):
        self.s = State("root")
        self.m = Machine({"root": dict(traps=[])}, DEFAULTS, {"calls": {
            "consume": dict(stream_op="consume", stream_class=STREAM),
            "read": dict(stream_op="read", stream_class=STREAM, body="body",
                         closed_exception="org.apache.hc.core5.http.StreamClosedException"),
            "auth": dict(status_equals=407, response_arg=0),
        }}, [], {})
        for name in ("a", "b"):
            self.s.locals[name] = self.s.symbol(name, "STATE", "REF_NULLABLE", name)
            self.s.symbols[name]["runtime_class"] = STREAM

    def invoke(self, target, name, t="java.lang.String"):
        return self.m.invoke(self.s, dict(method=target, type=t, args=[local(name)]),
                             None if t == "void" else local("out"))

    def test_only_the_consumed_entity_throws(self):
        self.invoke("consume", "a", "void")
        self.invoke("read", "b")
        self.assertEqual(self.s.locals["out"]["value"], "body")
        self.assertEqual(self.invoke("read", "a"), [])
        self.assertEqual(self.s.effects[-1]["exception"], "org.apache.hc.core5.http.StreamClosedException")

    def test_forks_do_not_share_consumption(self):
        before = self.s.fork()
        self.invoke("consume", "a", "void")
        self.assertFalse(before.consumed)

    def test_unrecognized_stream_cannot_be_assumed_closed(self):
        self.s.symbols["a"]["runtime_class"] = "OtherEntity"
        self.invoke("consume", "a", "void")
        self.assertIn("UNRESOLVED_STREAM_IDENTITY", self.s.limits)

    def test_challenge_depends_on_this_status(self):
        status = self.s.symbol("z", "FAULT_OUTCOME", "BV32", "tunnelResponse.code")
        self.s.last_attempt = 1
        self.s.hooks = (dict(attempt=1, fault_outcome_symbol="z"),)
        self.s.status_read = (("ref", "a"),)
        self.invoke("auth", "a", "boolean")
        for value in (407, 408, 503):
            eq = binary("==", status, const(value), self.s.symbols)
            verdict = check((eq, self.s.locals["out"]), self.s.symbols, 2000)
            self.assertEqual(verdict, "FEASIBLE" if value == 407 else "INFEASIBLE")
        self.invoke("auth", "b", "boolean")
        self.assertIn("UNRESOLVED_RESPONSE_IDENTITY", self.s.limits)

    def test_first_code_read_on_another_response_cannot_create_a_hook(self):
        self.s.heap["tunnelResponse"] = self.s.locals["a"]
        self.m.model["calls"]["getCode"] = dict(receiver_state="tunnelResponse",
            fault=dict(kind="status", name="z", origin="tunnelResponse.code",
                       hook=dict(logical="L1", attempt=1, stage="FOLLOWUP", boundary_candidates=["request_received"])))
        self.m.invoke(self.s, dict(method="getCode", type="int", args=[], base=local("b")), local("out"))
        self.assertIn("UNRESOLVED_RESPONSE_IDENTITY", self.s.limits)
        self.assertFalse(self.s.hooks)

    def test_uninstrumented_priority_unchanged(self):
        def effects(action, error, enabled):
            return [dict(kind="RESOURCE_OP", action=action, instrumented=enabled),
                    dict(kind="THROW_ESCAPE", exception=error)]
        for enabled in (False, True):
            diff = compare_observed_effects(effects("consume", "A", enabled), effects("close", "B", enabled))
            self.assertEqual(diff["category"], "RESOURCE_RELEASE" if enabled else "EXCEPTION_PROPAGATION")


if __name__ == "__main__":
    unittest.main()
