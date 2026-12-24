"""Regression tests for local sends, response identity and M1/M2 diagnostics."""
import json
from pathlib import Path
import sys
import unittest

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))
import extract_paths as cli
from symexec.machine import Machine, State
from symexec.terms import boolean, check


def fixture(name):
    return json.loads((M2 / "fixtures" / name).read_text(encoding="utf-8"))


def local(name, typ):
    return dict(k="local", name=name, type=typ)


class SendTests(unittest.TestCase):
    def test_normal_request_begins_at_one(self):
        m = Machine({}, cli.DEFAULTS, {}, [], {})
        s = State("root")
        for _ in range(2):
            self.assertTrue(m.effect(s, dict(kind="SEND_REQUEST")))
        self.assertEqual([e["attempt"] for e in s.effects], [1, 2])
        self.assertEqual(s.sends, 2)

    def test_local_count_and_explicit_attempt(self):
        m = Machine({}, cli.DEFAULTS, {}, [], {})
        s = State("root")
        effect = dict(kind="SEND_REQUEST", attempt=2)
        self.assertTrue(m.effect(s, effect))
        self.assertTrue(m.effect(s, dict(kind="SEND_REQUEST")))
        self.assertEqual([e["attempt"] for e in s.effects], [2, 3])
        self.assertEqual(s.sends, 2)
        self.assertEqual(effect["attempt"], 2)
        self.assertFalse(m.effect(s, dict(kind="SEND_REQUEST")))
        self.assertIn("SEND_LIMIT", s.limits)
        self.assertEqual(s.sends, 2)

    def test_invalid_or_repeated_attempt_does_not_emit(self):
        for n in (0, -1, True, "2", 1):
            with self.subTest(attempt=n):
                m = Machine({}, cli.DEFAULTS, {}, [], {})
                s = State("root")
                m.effect(s, dict(kind="SEND_REQUEST"))
                self.assertFalse(m.effect(s, dict(kind="SEND_REQUEST", attempt=n)))
                self.assertIn("INVALID_SEND_ATTEMPT", s.limits)
                self.assertEqual(len(s.effects), 1)

    def recover(self, returned=True, attempt=1, maximum=3, unrelated=False):
        model = fixture("okhttp_history_model.json")
        root = next(iter(model["retry_on_return"]))
        model["parameters"][root]["0"]["hook"]["attempt"] = attempt
        if unrelated:
            root = "other"
        constructor = next(k for k in model["calls"] if "#<init>" in k)
        engine = "okhttp3.internal.http.HttpEngine"
        obj = local("engine", engine)
        units = [
            dict(op="assign", lhs=local("ex", "java.io.IOException"),
                 rhs=dict(k="param", index=0, type="java.io.IOException")),
            dict(op="assign", lhs=obj, rhs={"k": "new", "type": engine, "class": engine}),
            dict(op="invoke", rhs=dict(k="invoke", base=obj, method=constructor, args=[],
                                       direct=True, type="void")),
            dict(op="return", arg=obj if returned else dict(k="null", type=engine)),
        ]
        m = Machine({root: dict(units=units, traps=[], result=engine)},
                    dict(cli.DEFAULTS, max_sends=maximum), model, [], {})
        path, = m.run(root)
        return path

    def test_retry_starts_after_injected_attempt(self):
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                s = self.recover(attempt=attempt)
                self.assertEqual(s.hooks[0]["attempt"], attempt)
                self.assertEqual(s.sends, 1)
                self.assertEqual(s.effects[0], dict(kind="SEND_REQUEST", method="POST",
                                                    logical="L1", attempt=attempt+1))

    def test_construction_alone_is_not_a_send(self):
        for s in (self.recover(returned=False), self.recover(unrelated=True)):
            self.assertEqual(s.sends, 0)
            self.assertFalse(any(e["kind"] == "SEND_REQUEST" for e in s.effects))

    def test_retry_cannot_exceed_global_send_bound(self):
        s = self.recover(maximum=1)
        self.assertIn("SEND_LIMIT", s.limits)
        self.assertFalse(s.effects)

    def test_no_retry_prediction_without_a_valid_hook(self):
        s = self.recover(attempt=0)
        self.assertIn("UNRESOLVED_RETRY", s.limits)
        self.assertEqual(s.sends, 0)


class StatusReadTests(unittest.TestCase):
    def setUp(self):
        self.model = fixture("httpclient5_connect_model.json")
        self.target = next(k for k in self.model["calls"] if "#getCode()" in k)
        self.typ = self.target.split("#")[0]
        self.m = Machine({}, cli.DEFAULTS, self.model, [], {})
        self.s = State("root")
        for i, key in enumerate(("a", "b")):
            self.s.locals[key] = dict(op="object", type_name=self.typ, site=i)

    def read_code(self, receiver, out, state=None):
        rhs = dict(method=self.target, type="int", args=[])
        if receiver is not None:
            rhs["base"] = local(receiver, self.typ)
        return self.m.invoke(state or self.s, rhs, local(out, "int"))

    def test_alias_reuses_one_symbol_and_hook(self):
        self.s.locals["alias"] = self.s.locals["a"]
        self.read_code("a", "first")
        self.read_code("alias", "second")
        self.assertEqual(self.s.locals["first"], self.s.locals["second"])
        self.assertEqual(len(self.s.hooks), 1)
        self.assertFalse(self.s.limits)

    def test_different_receivers_cut_only_the_affected_branch(self):
        self.read_code("a", "first")
        other = self.s.fork()
        self.assertEqual(self.read_code("b", "second", other), [])
        self.assertIn("MULTIPLE_FAULT_SITES", other.limits)
        self.assertNotIn("second", other.locals)
        self.read_code("a", "second")
        self.assertFalse(self.s.limits)
        self.assertEqual(self.s.locals["first"], self.s.locals["second"])

    def test_different_captured_objects_with_same_type(self):
        self.m.captures = [dict(field_name=name, coordinate="L1/1/CONNECT",
                                value_kind="NON_NULL_REF", value=self.typ, object_id="id-"+name)
                           for name in ("a", "b")]
        for name in ("a", "b"):
            self.s.locals[name] = self.m.state_field(self.s, name, self.typ)
        self.read_code("a", "first")
        self.assertEqual(self.read_code("b", "second"), [])
        self.assertIn("MULTIPLE_FAULT_SITES", self.s.limits)

    def test_second_getter_with_same_symbol_name(self):
        self.read_code("a", "first")
        other = self.target.replace("getCode", "otherCode")
        self.model["calls"][other] = self.model["calls"][self.target]
        self.target = other
        self.assertEqual(self.read_code("a", "second"), [])
        self.assertIn("MULTIPLE_FAULT_SITES", self.s.limits)

    def test_no_receiver_proof_no_reuse(self):
        self.read_code(None, "first")
        self.assertEqual(self.read_code(None, "second"), [])
        self.assertIn("MULTIPLE_FAULT_SITES", self.s.limits)

    def test_same_receiver_after_another_send(self):
        self.m.effect(self.s, dict(kind="SEND_REQUEST"))
        self.read_code("a", "first")
        self.m.effect(self.s, dict(kind="SEND_REQUEST"))
        self.assertEqual(self.read_code("a", "second"), [])
        self.assertIn("MULTIPLE_FAULT_SITES", self.s.limits)

    def test_different_injection_coordinates(self):
        self.read_code("a", "first")
        cfg = self.model["calls"][self.target]["fault"]
        for changes in (dict(attempt=2), dict(logical="L2"), dict(stage="READ_RESP"),
                        dict(boundary_candidates=["request_received"])):
            with self.subTest(changes=changes):
                self.model["calls"][self.target]["fault"] = dict(cfg, hook={**cfg["hook"], **changes})
                self.assertEqual(self.read_code("a", "out", self.s.fork()), [])

    def test_captured_response_alias_and_unknown_call(self):
        ctx = self.model["context"]
        rt = fixture("httpclient5_runtime_states.json")
        self.m.captures = cli.capture_bindings(rt, "old", ctx)
        ref = self.m.state_field(self.s, "tunnelResponse", self.typ)
        self.s.locals.update(a=ref, alias=ref)
        self.read_code("a", "first")
        self.read_code("alias", "second")
        self.assertEqual(self.s.locals["first"], self.s.locals["second"])
        self.assertFalse(self.s.limits)
        self.m.invoke(self.s, dict(method="unknown", type="void", args=[]), None)
        self.assertEqual(self.read_code("a", "third"), [])


class CutoffTests(unittest.TestCase):
    def setUp(self):
        self.graph = dict(methods={"root": dict(units=[0, 1])},
                          nodes=[dict(id=i, method="root", unit_index=i, kind="UNIT") for i in range(2)],
                          pdg_edges=[[0, 1, "DEPTH_CUTOFF_SUMMARY"]], max_call_depth=1)
        self.s = State("root", trace=(("root", 0),))
        self.limits = {0: {"M1_DEPTH_CUTOFF", "DEPTH_CUTOFF_SUMMARY"}}

    def anchor(self, code, site, backward):
        doc = dict(graphs={"old": self.graph}, affected_calls=[
            dict(side="OLD", anchor=0, change_ids=["c1"], backward_slice=backward)],
            diagnostics=[dict(side="OLD", code=code, node=site, sites=[site])])
        bodies = {"root": dict(units=[dict(op="nop"), dict(op="return")], traps=[], result="void")}
        return cli.analyze_side(doc, "old", bodies, {}, cli.DEFAULTS, {}, None)["anchors"][0]

    def test_trace_only_m1_limit_keeps_local_sat_but_anchor_partial(self):
        anchor = self.anchor("CALL_TARGET_INCOMPLETE", 1, [0])
        path, = anchor["paths"]
        self.assertEqual(path["feasibility"], "FEASIBLE")
        self.assertEqual(path["cutoffs"], ["CALL_TARGET_INCOMPLETE"])
        self.assertEqual(anchor["exploration_status"], "PARTIAL_BOUNDED")
        self.assertEqual(anchor["diagnostics"][0]["code"], "M1_INCOMPLETE_PROPAGATED")

    def test_slice_only_limit_does_not_taint_the_path(self):
        self.graph["nodes"].append(dict(id=2, kind="CALL", method="other"))
        anchor = self.anchor("CALL_TARGET_INCOMPLETE", 2, [0, 2])
        self.assertEqual(anchor["exploration_status"], "PARTIAL_BOUNDED")
        self.assertEqual(anchor["paths"][0]["cutoffs"], [])
        self.assertEqual(anchor["paths"][0]["feasibility"], "FEASIBLE")

    def test_standby_edge_and_actual_depth_limit(self):
        self.assertFalse(cli.m1_limits({}, "old", self.graph)[0])
        a = self.anchor("DEPTH_LIMIT", 0, [0])
        self.assertEqual(set(a["paths"][0]["cutoffs"]), self.limits[0])
        self.assertEqual(a["paths"][0]["feasibility"], "FEASIBLE")
        self.assertEqual(a["exploration_status"], "PARTIAL_BOUNDED")

    def test_structured_heap_access_and_side(self):
        self.graph["nodes"][0]["reads"] = ["[]"]
        doc = dict(diagnostics=[dict(code="HEAP_SCOPE_LIMIT", side="OLD", field="[]")])
        self.assertIn("HEAP_SCOPE_LIMIT", cli.m1_limits(doc, "old", self.graph)[0])
        self.assertFalse(cli.m1_limits(doc, "new", self.graph)[0])

    def test_m2_limits_remain_conservative(self):
        for limit in ("CALL_DEPTH_LIMIT", "UNKNOWN_CALL", "MULTIPLE_FAULT_SITES", "SEND_LIMIT"):
            with self.subTest(limit=limit):
                s = State("root", trace=self.s.trace, limits=(limit,))
                p = cli.make_path(s, self.graph, self.limits, "FEASIBLE")
                self.assertEqual(p["feasibility"], "UNKNOWN")
                self.assertEqual(p["path_condition"][-1]["reason"], limit)
                self.assertEqual(set(p["cutoffs"]), self.limits[0] | {limit})
                self.assertEqual(check(p["path_condition"], {}, 2000), "UNKNOWN")

    def test_solver_failure_is_not_attributed_to_m1(self):
        for status in ("UNKNOWN", "TIMEOUT"):
            with self.subTest(status=status):
                p = cli.make_path(self.s, self.graph, self.limits, status)
                self.assertEqual(p["feasibility"], status)
                self.assertEqual(p["path_condition"][-1]["reason"], "SMT_"+status)
                self.assertIn("SMT_"+status, p["cutoffs"])
        self.s.mark("SMT_TIMEOUT")
        self.assertEqual(cli.make_path(self.s, self.graph, {}, "FEASIBLE")["feasibility"], "TIMEOUT")

    def test_contradiction_is_still_infeasible(self):
        self.s.constrain(boolean(False))
        status = check(self.s.conditions, {}, 2000)
        self.assertEqual(cli.make_path(self.s, self.graph, self.limits, status)["feasibility"], "INFEASIBLE")

    def test_joint_solver_accepts_static_warning_but_blocks_local_unknown(self):
        from solver.joint_solver import solve_path_summaries
        doc = fixture("path_summaries_min.json")
        for side in doc["sides"].values():
            side["anchors"] = side["anchors"][:1]
        anchor = doc["sides"]["old"]["anchors"][0]
        anchor["exploration_status"] = "PARTIAL_BOUNDED"
        original = anchor["paths"][0]
        self.s.symbols = {v["name"]: v for v in original["symbols"]}
        self.s.conditions = tuple(original["path_condition"])
        self.s.effects = tuple(original["observed_effects"])
        self.s.hooks = tuple(original["injection_hooks"])
        for status, limits, expected in (("FEASIBLE", (), "SAT"),
                                         ("FEASIBLE", ("MULTIPLE_FAULT_SITES",), "UNKNOWN"),
                                         ("TIMEOUT", (), "UNKNOWN")):
            with self.subTest(status=status, limits=limits):
                self.s.limits = limits
                path = cli.make_path(self.s, self.graph, self.limits, status)
                anchor["paths"] = [dict(path, path_id=original["path_id"])]
                result = solve_path_summaries(doc, fixture("runtime_states_min.json"),
                                              enable_fallback_enum=False)
                goal, = result["goals"]
                self.assertEqual(goal["solver_status"], expected)
                self.assertIn("M1_DEPTH_CUTOFF", goal["cutoffs"])


if __name__ == "__main__":
    unittest.main()
