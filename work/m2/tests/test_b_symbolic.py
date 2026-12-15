"""Run with python -m unittest discover -s work/m2/tests -p test_b_symbolic.py -v."""
import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b_example import build, M2, MODEL
sys.path.insert(0, str(M2))
import extract_paths as cli
from symexec.machine import Machine, State
from symexec.terms import binary, boolean, check, const, instance, neg, subtype


def machine(units, model=None, **bounds):
    return Machine({"root": dict(units=units, result="void", traps=[])},
                   {**cli.DEFAULTS, **bounds}, model or {}, [], {})


def call(name):
    return dict(op="invoke", rhs=dict(k="invoke", method=name, direct=True, args=[], type="void"))


class InterpreterTests(unittest.TestCase):
    def test_unknown_not_a_free_boolean(self):
        self.assertEqual(check([dict(op="unknown", reason="unresolved", site="4")], {}, 2000), "UNKNOWN")

    def test_no_implicit_capture_fallback(self):
        m = machine([])
        for bindings, expected in (([], "STATE_MISSING"), (
                [dict(field_name="enabled", coordinate="L1/1/SEND_REQ", value_kind="BOOL", value=True)]*2,
                "STATE_AMBIGUOUS")):
            m.captures = bindings
            state = State("root")
            m.state_field(state, "enabled", "boolean")
            self.assertIn(expected, state.limits)

    def test_finite_string_set(self):
        model = dict(parameters={"root": {"0": dict(role="INPUT", name="method", values=["GET", "POST"])}})
        m = machine([], model)
        s = State("root")
        v = m.parameter(s, dict(index=0, type="java.lang.String"))
        s.constrain(binary("==", v, const("DELETE", "FINITE_STRING"), s.symbols))
        self.assertEqual(check(s.conditions, s.symbols, 2000), "INFEASIBLE")

    def test_signed_overflow_both_widths(self):
        for sort, width in (("BV32", 32), ("BV64", 64)):
            maximum = const(2**(width-1)-1, sort)
            value = binary("+", maximum, const(1, sort), {})
            self.assertEqual(check([binary(">=", value, const(0, sort), {})], {}, 2000), "INFEASIBLE")

    def test_lcmp(self):
        a = dict(op="cmp", left=const(3, "BV64"), right=const(-1, "BV64"))
        self.assertEqual(check([binary("<", a, const(0), {})], {}, 2000), "INFEASIBLE")

    def test_boolean_polarity(self):
        s = State("root")
        b = s.symbol("enabled", "INPUT", "BOOL", "retry")
        self.assertEqual(binary("==", b, const(0), s.symbols), neg(b))

    def test_type_and_null(self):
        s = State("root")
        x = s.symbol("ex", "FAULT_OUTCOME", "REF_NULLABLE", "io")
        timeout = instance(x, "java.net.SocketTimeoutException")
        for excluded in (dict(op="is_null", arg=x), neg(instance(x, "java.io.IOException"))):
            self.assertEqual(check([timeout, excluded], s.symbols, 2000), "INFEASIBLE")
        self.assertTrue(subtype("java.net.SocketTimeoutException", "java.io.InterruptedIOException"))

    def test_loop_limit(self):
        m = machine([dict(op="goto", target=0)], max_visits=2)
        self.assertIn("LOOP_UNROLL_LIMIT", m.run("root")[0].limits)

    def test_depth_limit(self):
        m = machine([call("root")], max_call_depth=1)
        self.assertIn("CALL_DEPTH_LIMIT", m.run("root")[0].limits)

    def test_sends(self):
        m = machine([call("Demo#send(I)V")]*2, MODEL, max_sends=1)
        path, = m.run("root")
        self.assertIn("SEND_LIMIT", path.limits)
        self.assertEqual(len(path.effects), 1)

    def test_unknown_call_invalidates_heap(self):
        m = machine([call("unmodeled"), dict(op="return")])
        s, = m.run("root")
        self.assertTrue(s.invalidated)
        self.assertIn("UNKNOWN_CALL", s.limits)

    def test_first_handler_and_unwind(self):
        m = machine([call("fail"), dict(op="return"), dict(op="return"), dict(op="return")])
        m.methods["root"]["traps"] = [
            dict(begin=0, end=1, type="java.io.InterruptedIOException", handler=2),
            dict(begin=0, end=1, type="java.io.IOException", handler=3)]
        m.methods["fail"] = dict(units=[dict(op="throw", arg=dict(k="new", type="java.net.SocketTimeoutException",
                                              **{"class": "java.net.SocketTimeoutException"}))],
                                 traps=[], result="void")
        s, = m.run("root")
        self.assertEqual(s.trace, (("root", 0), ("fail", 0), ("root", 2)))

    def test_status_binding(self):
        fault = dict(kind="status", name="z_status", hook=dict(stage="READ_RESP", logical="q", attempt=1,
                     boundary_candidates=["after_request_body_read"]), origin="response.code")
        m = machine([dict(op="assign", lhs=dict(k="local", name="v"),
                          rhs=dict(k="invoke", direct=True, method="code", type="int", args=[])),
                     dict(op="return")], {"calls": {"code": {"fault": fault}}})
        s, = m.run("root")
        self.assertEqual(s.symbols[s.hooks[0]["fault_outcome_symbol"]]["role"], "FAULT_OUTCOME")

    def test_switch_shared_destination(self):
        m = machine([dict(op="switch", arg=dict(k="param", type="int", index=0),
                          cases={"3": 1, "7": 1}, default=2), dict(op="return"), dict(op="return")],
                    {"parameters": {"root": {"0": {"role": "INPUT", "name": "x"}}}})
        paths = [s for s in m.run("root") if 1 in s.hits]
        self.assertEqual(len(paths), 2)
        self.assertEqual([s.conditions[0]["right"]["value"] for s in paths], [3, 7])

    def test_field_write_after_capture(self):
        m = machine([])
        s = State("root")
        ref = dict(k="field", owner="Demo", name="enabled", type="boolean", signature="Demo.enabled")
        m.write(s, ref, boolean(False))
        self.assertEqual(m.read(s, ref), boolean(False))

    def test_finite_array(self):
        m = machine([], {"parameters": {"root": {"0": {"value": [3, 9]}}}})
        expr = dict(k="array", type="int", base=dict(k="param", index=0, type="int[]"),
                    index=dict(k="const", value=1, type="int"))
        self.assertEqual(m.read(State("root"), expr), const(9))

    def test_conservative_retry_and_m1_cutoff(self):
        anchor = dict(anchor=7, guards=[1], stage_candidate_indices=[0])
        doc = dict(stage_candidates=[dict(side="OLD", stage="RETRY", status="HEURISTIC_CANDIDATE")],
                   diagnostics=[dict(code="DEPTH_LIMIT", side="OLD", sites=[7])])
        notes = []
        self.assertEqual(cli.stages_for(doc, "old", anchor, {}, notes), [])
        self.assertEqual(notes[0]["code"], "RETRY_CANDIDATE_REJECTED")
        graph = dict(pdg_edges=[[7, 8, "DEPTH_CUTOFF_SUMMARY"]])
        self.assertIn("DEPTH_CUTOFF_SUMMARY", cli.m1_limits(doc, "old", graph)[7])
        self.assertFalse(cli.m1_limits(doc, "new", graph)[7])


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.work.cleanup)
        cls.dir = d = Path(cls.work.name)
        build(d)
        cls.doc = cli.load(d/"program_analysis.json")
        cls.states = cli.load(d/"runtime_states.json")
        args = ["--program-analysis", d/"program_analysis.json", "--runtime-states", d/"runtime_states.json"]
        cls.has_a = (M2/"solve_paths.py").is_file()
        if cls.has_a:
            subprocess.run([sys.executable, M2/"solve_paths.py", *args, "--no-fallback-enum",
                            "--out", d/"test_goals.json"], env={**os.environ, "M2_MODEL": str(d/"model.json")},
                           check=True)
            cls.summary = cli.load(d/"path_summaries.generated.json")
        else:
            subprocess.run([sys.executable, M2/"extract_paths.py", *args, "--model", d/"model.json",
                            "--out", d/"paths.json"], check=True)
            cls.summary = cli.load(d/"paths.json")

    def test_provenance(self):
        self.assertEqual(self.summary["m1_analysis_sha256"], cli.digest(self.dir/"program_analysis.json"))
        self.assertEqual(self.summary["bounds"], cli.DEFAULTS)
        for side in ("old", "new"):
            rows = self.summary["sides"][side]["anchors"]
            self.assertEqual(len(rows), sum(a["side"] == side.upper() for a in self.doc["affected_calls"]))
            self.assertTrue(all(a["exploration_status"] == "COMPLETE" for a in rows))

    def test_wrong_jar_or_snapshot(self):
        jars = {side: self.dir/(side+".jar") for side in ("old", "new")}
        with self.assertRaisesRegex(ValueError, "JAR_IDENTITY_MISMATCH"):
            cli.verify_versions(self.doc, self.states, dict(jars, old=jars["new"]))
        rt = copy.deepcopy(self.states)
        rt["new_version"]["jar_sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "STATE_IDENTITY_MISMATCH"):
            cli.verify_versions(self.doc, rt, jars)

    def test_bound_stage(self):
        for logical, expected in (("L0", False), ("L1", True)):
            result = cli.capture_bindings(self.states, "old", dict(MODEL["context"], logical=logical))
            self.assertIs(result[0]["value"], expected)
        self.assertFalse(cli.capture_bindings(self.states, "old", dict(MODEL["context"], attempt=2)))

    def test_output_paths(self):
        for side in ("old", "new"):
            paths = [p for a in self.summary["sides"][side]["anchors"] for p in a["paths"]]
            self.assertGreater(len(paths), 0)
            self.assertEqual(len(paths), len({p["path_id"] for p in paths}))
            self.assertTrue(any(p["injection_hooks"] for p in paths))
            self.assertTrue(all(p["feasibility"] == "FEASIBLE" for p in paths))
            self.assertTrue(any(e.get("value") == const(503) for p in paths for e in p["observed_effects"]))
            self.assertEqual(any(e["kind"] == "THROW_ESCAPE" for p in paths for e in p["observed_effects"]),
                             side == "old")

    def test_joint_smt(self):
        if not self.has_a:
            self.skipTest("A solver absent")
        goals = cli.load(self.dir/"test_goals.json")["goals"]
        candidates = [g for g in goals if g["solver_status"] == "SAT" and
                      g["observed_difference"]["category"] == "RETRY_COUNT"]
        self.assertTrue(candidates)
        for goal in candidates:
            self.assertEqual(goal["generation_source"], "JOINT_SMT")
            self.assertEqual(goal["fault_plan"]["fault_type"], "withhold_response")
            self.assertIn("old=1 vs new=2", goal["observed_difference"]["description"])
            self.assertEqual(goal["shared_inputs"]["u_read_timeout_ms"], 250)
            self.assertGreater(goal["fault_plan"]["delay_ms"], goal["shared_inputs"]["u_read_timeout_ms"])

    def test_optional_plan_calibration(self):
        if not self.has_a or not (M2.parent/"harness/build/agent.jar").is_file():
            self.skipTest("A Harness absent")
        from solver.harness_verifier import verify_goal_on_harness
        goals = cli.load(self.dir/"test_goals.json")["goals"]
        g = next(g for g in goals if g["solver_status"] == "SAT" and
                 g["observed_difference"]["category"] == "RETRY_COUNT")
        # Transfer only the proposed physical plan to C1. Its JARs are not the Demo JARs.
        verification = verify_goal_on_harness(g, "C1", "2.7.5", "3.2.0")
        self.assertTrue(verification["injection_activated"])
        self.assertEqual(verification["old_observable"]["server_request_count"], 1)
        self.assertEqual(verification["new_observable"]["server_request_count"], 2)


if __name__ == "__main__":
    unittest.main()
