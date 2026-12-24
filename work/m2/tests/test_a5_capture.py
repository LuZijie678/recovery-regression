"""A5 capture, provenance, observation-only responses and joint grounding."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))

from extract_paths import capture_bindings, load
from solver.contracts import validate_runtime_states
from solver.joint_solver import solve_path_summaries
from solver.state_capture import compare_capture_sites, parse_agent_snapshots
from symexec.machine import Machine, State


SITE = dict(class_name="okhttp3.internal.http.HttpEngine", method_name="followUpRequest",
            descriptor="()Lokhttp3/Request;")
CTX = dict(logical="L1", attempt=1, stage="FOLLOWUP", capture_location=SITE)
CODE = dict(origin="THIS_FIELD", owner_class="okhttp3.Response", field_name="userResponse.code",
            jvm_type="I", value_kind="INT", value=200)


def event(**changes):
    return {**CTX, "ev": "STATE_SNAPSHOT", "run": "r", "src": "agent", "ver": "v",
            "bindings": [dict(CODE)], **changes}


def parse(*events):
    return parse_agent_snapshots(list(events), "OLD", run="r", version="v")


def machine(rows, ctx=CTX):
    return Machine({}, {}, {}, capture_bindings(dict(states=rows), "old", ctx), {})


def codes(diags):
    return [d["code"] for d in diags]


class CaptureTest(unittest.TestCase):
    def test_ignore_foreign_events(self):
        states, diags = parse(event(run="r2"), event(ver="v2"), event(src="server"), event())
        self.assertEqual(len(states), 1)
        self.assertEqual(codes(diags), ["STATE_RUN_MISMATCH"] * 3)

    def test_invalid_snapshots_reported(self):
        for change in (dict(attempt=True), dict(attempt=-1), dict(logical="-"),
                       dict(stage=""), dict(capture_location={})):
            states, diags = parse(event(**change))
            self.assertFalse(states)
            self.assertEqual(codes(diags), ["STATE_INVALID_COORDINATE", "STATE_CAPTURE_EMPTY"])
        self.assertIn("STATE_INVALID_BINDING", codes(parse(event(bindings=[{}]))[1]))

    def test_unobserved_method_and_missing_field_are_distinct(self):
        def applied(method):
            return event(ev="STATE_HOOK_APPLIED",
                         detail=f"FOLLOWUP/THIS_FIELD:client <- okhttp3/internal/http/HttpEngine#{method}*")
        _, diags = parse(applied("sameConnection"), applied("followUpRequest"), event())
        self.assertCountEqual(codes(diags), ["STATE_LOCATION_UNOBSERVED", "STATE_MISSING"])
        self.assertEqual(next(d["field_name"] for d in diags if d["code"] == "STATE_MISSING"), "client")

    def test_field_with_null_parent_is_unknown(self):
        state, diags = parse(event(bindings=[dict(CODE, value_kind="UNKNOWN", value="NULL_PARENT:userResponse.code")]))
        self.assertEqual(codes(diags), ["FIELD_CAPTURE_UNKNOWN"])
        self.assertEqual(diags[0]["capture_location"], SITE)
        self.assertEqual(state[0]["bindings"][0]["value_kind"], "UNKNOWN")

    def test_duplicate_does_not_pick_first_or_last(self):
        rows, diags = parse(event(), event(bindings=[dict(CODE, value=408)]))
        self.assertEqual(codes(diags), ["STATE_AMBIGUOUS"])
        s = State("root")
        machine(rows).state_field(s, CODE["field_name"], "int", CODE["owner_class"])
        self.assertIn("STATE_AMBIGUOUS", s.limits)
        self.assertFalse(s.conditions)

    def test_match_all_coordinates_and_validate_owner(self):
        rows, _ = parse(event(logical="L0"), event(attempt=2), event(stage="READ_RESP"),
                        event(capture_location=dict(SITE, method_name="sameConnection")),
                        event(bindings=[dict(CODE, origin="ARG_FIELD")]), event())
        m = machine(rows + [dict(rows[-1], side="NEW")])
        self.assertEqual(len(m.captures), 1)
        self.assertEqual(m.captures[0]["coordinate"], "L1/1/FOLLOWUP")
        s = State("root")
        m.state_field(s, CODE["field_name"], "int", "OtherResponse")
        self.assertIn("STATE_MISSING", s.limits)

    def test_normal_code_never_pins_a_fault(self):
        rows, _ = parse(event())
        b = rows[0]["bindings"][0]
        self.assertTrue(b["observation_only"])
        for marked in (True, False):
            if not marked:  # older captures have no marker
                b.pop("observation_only")
            s = State("root")
            machine(rows).state_field(s, CODE["field_name"], "int", CODE["owner_class"])
            self.assertIn("STATE_OBSERVATION_ONLY", s.limits)
            self.assertFalse(s.conditions)
            sym, = s.symbols.values()
            self.assertEqual(sym["capture_location"], SITE)
            self.assertEqual(sym["binding_origin"], "THIS_FIELD")

    def test_compare_sites_not_values_or_object_ids(self):
        rows, _ = parse(event())
        other = deepcopy(rows)
        other[0]["bindings"][0].update(value=408, object_id="elsewhere")
        self.assertFalse(compare_capture_sites(rows, other))
        other[0]["bindings"][0].update(owner_class="other.Response")
        self.assertEqual(codes(compare_capture_sites(rows, other)), ["STATE_SOURCE_CHANGED"])
        other[0]["attempt"] = 2
        self.assertEqual(codes(compare_capture_sites(rows, other)), ["STATE_SIDE_MISSING"] * 2)

    def test_pre_send_parameter_is_local_state(self):
        model = load(M2/"fixtures/okhttp_history_model.json")
        root = next(k for k in model["contexts"] if k.startswith("okhttp3.RealCall#"))
        ctx = model["contexts"][root]
        arg = dict(CODE, origin="ARG_FIELD", owner_class="okhttp3.RealCall", field_name="@parameter1",
                   jvm_type="Z", value_kind="BOOL", value=False)
        rows, _ = parse(event(**ctx, bindings=[arg]), event(**dict(ctx, attempt=1), bindings=[dict(arg, value=True)]))
        s, m = State(root), machine(rows, ctx)
        m.model = model
        m.parameter(s, dict(index=1, type="boolean"))
        sym, = s.symbols.values()
        self.assertEqual((sym["role"], sym["origin"]), ("STATE", "@parameter1@L1/0/LIB_CALL"))
        self.assertTrue(s.conditions)
        self.assertFalse(s.limits)

    def test_route_summary_requires_exact_receiver(self):
        model = load(M2/"fixtures/okhttp_history_model.json")
        target = "okhttp3.Connection#route()Lokhttp3/Route;"
        s, m = State("root"), machine([])
        receiver = s.symbol("r", "STATE", "REF_NULLABLE", "conn")
        s.heap["conn"] = receiver
        s.symbols["r"]["runtime_class"] = "other.Connection"
        self.assertIsNone(m.read_only_call(s, target, "okhttp3.Route", model["calls"][target], receiver, None))


class JointTest(unittest.TestCase):
    def setUp(self):
        self.rt = load(M2/"fixtures/runtime_states_min.json")
        self.doc = load(M2/"fixtures/path_summaries_min.json")
        for side in self.doc["sides"].values():
            side["anchors"] = side["anchors"][:1]

    def solve(self):
        return solve_path_summaries(self.doc, self.rt, enable_fallback_enum=False)

    def test_wrong_request_attempt_stage_and_method_cannot_change_plan(self):
        original = self.solve()["goals"]
        self.assertTrue(any(g["solver_status"] == "SAT" for g in original))
        for changes in [dict(logical="L0"), dict(attempt=2), dict(stage="FOLLOWUP"),
                        dict(capture_location=SITE)]:
            unrelated = deepcopy(self.rt["states"][-2])
            unrelated.update(changes)
            for b in unrelated["bindings"]:
                if b["field_name"] == "client.readTimeout":
                    b["value"] = 30000
                if b["field_name"] == "client.retryOnConnectionFailure":
                    b["value"] = False
            self.rt["states"].insert(0, unrelated)
        self.assertEqual(self.solve()["goals"], original)

    def test_ambiguous_send_is_not_sat(self):
        self.rt["states"].append(deepcopy(self.rt["states"][0]))
        result = self.solve()
        self.assertIn("STATE_AMBIGUOUS", codes(result["diagnostics"]))
        self.assertEqual(result["summary"]["sat_count"], 0)
        self.assertGreater(result["summary"]["unknown_count"], 0)

    def test_no_suffix_or_wrong_owner_matching(self):
        b = self.rt["states"][0]["bindings"][0]
        for changes in (dict(field_name="extra.client.retryOnConnectionFailure"),
                        dict(field_name="client.retryOnConnectionFailure", owner_class="other.Client")):
            b.update(changes)
            result = self.solve()
            self.assertIn("STATE_MISSING", codes(result["diagnostics"]))
            self.assertEqual(result["summary"]["sat_count"], 0)

    def test_bad_attempt_is_not_one(self):
        for attempt in (True, -1):
            self.rt["states"][0]["attempt"] = attempt
            self.assertTrue(validate_runtime_states(self.rt))
            self.assertEqual(self.solve()["summary"]["sat_count"], 0)

    def test_two_timeouts_do_not_silently_choose_max(self):
        # With no driver-settable timeout, the plan needs an unambiguous observation.
        for side in self.doc["sides"].values():
            path, = side["anchors"][0]["paths"]
            for sym in path["symbols"]:
                if sym["role"] == "INPUT":
                    sym["role"] = "INTERNAL"
        fields = self.rt["states"][0]["bindings"]
        timeout = next(b for b in fields if b["field_name"] == "client.readTimeout")
        fields.append(dict(timeout, value=30000))
        result = self.solve()
        self.assertIn("STATE_TIMEOUT_UNRESOLVED", codes(result["diagnostics"]))
        self.assertFalse(any(g["solver_status"] == "SAT" and g["fault_plan"]["fault_type"] == "withhold_response"
                             for g in result["goals"]))


if __name__ == "__main__":
    unittest.main()
