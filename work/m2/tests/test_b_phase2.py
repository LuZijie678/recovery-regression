"""B5--B8 regressions including a compiled Java/TypedJimple catch example."""
import copy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))
sys.path.insert(0, str(M2 / "tests"))
import b_example
import extract_paths as cli
from audit_paths import hook_issues, profile
from symexec.hooks import BOUNDARIES, check_repeated_send, hook_error, retry_trace
from symexec.machine import Machine, State
from symexec.terms import boolean, check, const, instance, neg

MODEL = cli.load(M2/"fixtures/okhttp_history_model.json")
TIMEOUT = "java.net.SocketTimeoutException"
IO = "java.io.IOException"
SSL = "javax.net.ssl.SSLHandshakeException"
CAUSE = "java.io.IOException#getCause()Ljava/lang/Throwable;"
HOOK = dict(stage="READ_RESP", boundary_candidates=["after_request_body_read"],
            logical="L1", attempt=1)


def machine(model=MODEL, captures=()):
    return Machine({}, cli.DEFAULTS, model, captures, {})


def local(name, t="int"):
    return dict(k="local", type=t, name=name)


def call(method):
    return dict(op="invoke", rhs=dict(k="invoke", type="void", method=method, args=[], direct=True))


def read(m, state, target, result, base="obj"):
    return m.invoke(state, dict(method=target, type=result, args=[],
                                base=local(base, target.split("#")[0])), local("v", result))


class GapTests(unittest.TestCase):
    def test_first_problem_site_and_fork_isolation(self):
        m = machine()
        s = State("f", trace=(("f", 0), ("f", 1)))
        m.problem(s, "STATE_MISSING", "client")
        b = s.fork()
        b.pc = 1
        m.problem(b, "UNKNOWN_CALL", "other")
        graph = {"methods": {"f": {"units": [11, 22]}}}
        p = cli.make_path(b, graph, {}, "FEASIBLE")
        self.assertEqual(len(s.issues), 1)
        self.assertEqual(p["path_condition"][-1]["site"], "11")
        self.assertEqual([d["node"] for d in p["path_issues"]], [11, 22])

    def test_group_by_root_and_source_not_by_anchor_or_read_count(self):
        s = State("f", trace=(("f", 0), ("f", 1)))
        m = machine()
        for i in range(2):
            s.pc = i
            m.problem(s, "STATE_MISSING", "client")
        p = cli.make_path(s, {"methods": {"f": {"units": [2, 3]}}}, {}, "FEASIBLE")
        anchors = [dict(method=root, paths=[dict(p, path_id=str(i))])
                   for i, root in enumerate(("f", "f", "g"))]
        r = profile({"sample": dict(sides={"old": dict(anchors=anchors)})})
        self.assertEqual(r["unique_gaps"], 2)
        self.assertEqual(r["primary"], {"STATE_MISSING": 3})
        self.assertEqual(r["gaps"][0]["records"], 2)
        self.assertEqual(r["gaps"][0]["example"]["node"], 2)


class SummaryTests(unittest.TestCase):
    def test_getters_use_only_matching_receiver_and_owner(self):
        for target, cfg in MODEL["calls"].items():
            if "receiver_field" not in cfg:
                continue
            field = cfg["receiver_field"]
            t, kind, val = (("int", "INT", 407) if field in ("code", "port")
                            else ("java.lang.String", "STRING_CONST", "https"))
            if field == "route":
                t, kind, val = "okhttp3.Route", "NON_NULL_REF", "okhttp3.Route"
            binding = dict(coordinate="L1/1/SEND_REQ", field_name="obj."+field,
                           value_kind=kind, value=val, owner_class=cfg.get("requires_receiver", target.split("#")[0]))
            for correct in (True, False):
                with self.subTest(target=target, correct=correct):
                    m = machine(captures=[binding if correct else dict(binding, owner_class="Other")])
                    s = State("root")
                    s.locals["obj"] = s.symbol("o", "STATE", "REF_NULLABLE", "obj")
                    if "requires_receiver" in cfg:
                        s.symbols["o"]["runtime_class"] = cfg["requires_receiver"]
                        s.heap["obj"] = s.locals["obj"]
                    s.constrain(neg(dict(op="is_null", arg=s.locals["obj"])))
                    s.heap["keep"] = boolean(True)
                    read(m, s, target, t)
                    self.assertEqual("STATE_MISSING" in s.limits, not correct)
                    self.assertEqual(s.locals["v"], s.heap["obj."+field])
                    self.assertIn("keep", s.heap)
                    self.assertFalse(s.invalidated or s.hooks)
                    if correct and field == "route":
                        self.assertIn(neg(dict(op="is_null", arg=s.locals["v"])), s.conditions)
                    elif correct:
                        self.assertEqual(s.conditions[-1]["right"]["value"], val)

    def test_getter_null_takes_exception_without_read(self):
        for target, cfg in MODEL["calls"].items():
            if "receiver_field" not in cfg:
                continue
            m, s = machine(), State("root")
            m.methods["root"] = {"traps": []}
            s.locals["obj"] = dict(op="null")
            self.assertEqual(read(m, s, target, "int"), [])
            self.assertEqual(s.effects[0]["exception"], "java.lang.NullPointerException")
            self.assertFalse(s.heap)

    def test_ssl_cause_is_stable_nullable_and_not_an_input(self):
        m, s = machine(), State("root")
        s.locals["obj"] = s.symbol("z", "FAULT_OUTCOME", "REF_NULLABLE", "io")
        s.constrain(instance(s.locals["obj"], SSL))
        read(m, s, CAUSE, "java.lang.Throwable")
        value = s.locals["v"]
        read(m, s, CAUSE, "java.lang.Throwable")
        self.assertEqual(value, s.locals["v"])
        self.assertEqual(s.symbols[value["name"]]["role"], "INTERNAL")
        self.assertFalse(s.limits or s.invalidated)
        cert = instance(value, "java.security.cert.CertificateException")
        for pred in (cert, neg(cert), dict(op="is_null", arg=value)):
            self.assertEqual(check([*s.conditions, pred], s.symbols, 2000), "FEASIBLE")

    def test_getcause_without_type_proof_and_unknown_calls_invalidate(self):
        for target in (CAUSE, "Other#getCause()Ljava/lang/Throwable;"):
            m, s = machine(), State("root")
            s.locals["obj"] = s.symbol("z", "FAULT_OUTCOME", "REF_NULLABLE", "io")
            s.heap["old"] = const(7)
            read(m, s, target, "java.lang.Throwable")
            self.assertTrue(s.invalidated)
            self.assertFalse(s.heap)
            self.assertIn("UNKNOWN_CALL", s.limits)


def events():
    return [dict(run="r", src="agent", logical="L1", attempt=n, ev=ev, detail=detail)
            for n, ev, detail in ((1, "SEND_REQ", ""), (1, "RECOVER_EXCEPTION", TIMEOUT),
                                  (1, "RECOVER_RESULT", "non-null"), (2, "SEND_REQ", ""))]


class HookTests(unittest.TestCase):
    def test_physical_boundaries_match_part_a(self):
        from solver.fault_model import STAGE_DEFAULT_BOUNDARIES
        self.assertEqual(BOUNDARIES, {s: set(v) for s, v in STAGE_DEFAULT_BOUNDARIES.items()})
        self.assertIsNone(hook_error(HOOK, "exception", 3))
        for change in (dict(logical=""), dict(attempt=True), dict(attempt=4),
                       dict(stage="CONNECT"), dict(boundary_candidates=[]),
                       dict(boundary_candidates=["request_received"]),
                       dict(boundary_candidates=["after_request_body_read", "bad"])):
            self.assertTrue(hook_error(dict(HOOK, **change), "exception", 3))
        self.assertTrue(hook_error(dict(HOOK, boundary_candidates=["during_response_body"]), "status", 3))

    def test_hook_conflicting_with_send_or_capture_is_rejected(self):
        for change in (dict(logical="L2"), dict(attempt=2), dict(stage="CONNECT")):
            cfg = dict(kind="exception", hook=dict(HOOK, **change), name="z", origin="io",
                       exceptions=[TIMEOUT])
            m = machine({"calls": {"io": {"fault": cfg}}})
            s = State("root")
            m.effect(s, dict(kind="SEND_REQUEST", logical="L1"))
            self.assertFalse(m.invoke(s, call("io")["rhs"], None))
            self.assertFalse(s.hooks)
            self.assertIn("INVALID_INJECTION_HOOK", s.limits)
        self.assertTrue(hook_error(HOOK, "exception", 3, context=dict(logical="L1", attempt=2)))

    def test_audit_requires_fault_symbol_and_consistent_send(self):
        p = dict(injection_hooks=[dict(HOOK, fault_outcome_symbol="z")],
                 symbols=[dict(name="z", role="INPUT", sort="REF_NULLABLE")],
                 observed_effects=[dict(kind="SEND_REQUEST", logical="L1", attempt=2)])
        self.assertTrue(hook_issues(p, 3))
        p["symbols"][0]["role"] = "FAULT_OUTCOME"
        self.assertFalse(hook_issues(p, 3))
        p["observed_effects"][0]["attempt"] = 3
        self.assertTrue(hook_issues(p, 3))

    def test_retry_requires_ordered_single_run(self):
        self.assertTrue(retry_trace(events(), "L1", 1))
        for i, change in ((3, {"attempt": 3}), (1, {"run": "other"}), (3, {"logical": "L2"}),
                          (1, {"ev": "FOLLOWUP_RESULT"}), (2, {"detail": "null"})):
            rows = events()
            rows[i].update(change)
            self.assertFalse(retry_trace(rows, "L1", 1))
        self.assertFalse(retry_trace(list(reversed(events())), "L1", 1))

    def test_no_hook_guard_and_trace_cannot_create_a_hook(self):
        a = dict(anchor=8, guards=[7], stage_candidate_indices=[0])
        version = {"jar_sha256": "a"}
        doc = dict(old_version=version, stage_candidates=[dict(side="OLD", stage="RETRY")])
        ev = dict(guard=7, guard_passed=True, jar_sha256="a", agent_events=events(),
                  logical="L1", attempt=1)
        model = dict(retry_evidence={"old": {"8": ev}})
        candidate, = cli.stages_for(doc, "old", a, model, [])
        self.assertEqual(candidate["attempt"], 2)
        self.assertEqual(candidate["boundary_candidates"], [])
        p = dict(injection_hooks=[], jimple_nodes=[7, 8], observed_effects=[
            dict(kind="SEND_REQUEST", logical="L1", attempt=i) for i in (1, 2)])
        self.assertEqual(check_repeated_send(p, ev, a, version), "TRACE_CONFIRMED")
        p["jimple_nodes"] = [8]
        self.assertEqual(check_repeated_send(p, ev, a, version), "GUARD_NOT_ON_PATH")
        for change in ({"guard_passed": False}, {"guard": 6}, {"jar_sha256": "b"},
                       {"agent_events": [], "exception_between": True}):
            model["retry_evidence"]["old"]["8"] = dict(ev, **change)
            self.assertEqual(cli.stages_for(doc, "old", a, model, []), [])
        self.assertFalse(p["injection_hooks"])


class ExceptionTests(unittest.TestCase):
    def test_compiled_catch_reads_the_fault_update(self):
        # Same source as the B fixture: NEW normally retries when enabled is true.
        # The fault summary is the only change. EOF must still reach the other handler.
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            b_example.build(d)
            model = copy.deepcopy(b_example.MODEL)
            model["calls"]["Demo#read()V"]["fault"]["exception_updates"] = {
                TIMEOUT: {"enabled": dict(sort="BOOL", value=False)}}
            b_example.write(d/"model.json", model)
            subprocess.run([sys.executable, M2/"extract_paths.py", "--program-analysis",
                            d/"program_analysis.json", "--model", d/"model.json",
                            "--runtime-states", d/"runtime_states.json", "--out", d/"paths.json"],
                           check=True, capture_output=True)
            anchors = cli.load(d/"paths.json")["sides"]["new"]["anchors"]
            paths = [p for a in anchors for p in a["paths"]]
            timeout = [p for p in paths if p["fault_updates"]]
            self.assertTrue(timeout)
            for p in timeout:
                self.assertEqual(p["feasibility"], "FEASIBLE")
                self.assertEqual(p["fault_updates"][0]["value"], boolean(False))
                self.assertEqual(p["observed_effects"][-1], dict(kind="THROW_ESCAPE", exception=TIMEOUT))
                self.assertEqual(sum(e["kind"] == "SEND_REQUEST" for e in p["observed_effects"]), 1)
            self.assertTrue(any(not p["fault_updates"] and any(
                e.get("value") == const(503) for e in p["observed_effects"]) for p in paths))

    def execute(self, updates, handlers=None):
        field = dict(k="field", type="boolean", name="enabled", owner="Demo", signature="Demo.enabled")
        captured = dict(field_name="Demo.enabled", owner_class="Demo", value_kind="BOOL",
                        value=True, coordinate="L1/1/SEND_REQ")
        cfg = dict(kind="exception", hook=HOOK, exceptions=[TIMEOUT, IO], origin="io",
                   name="z", exception_updates=updates)
        m = machine({"calls": {"io": {"fault": cfg}}}, [captured])
        m.methods = {
            "root": dict(result="boolean", traps=handlers if handlers is not None else [
                dict(begin=1, end=2, type="java.io.InterruptedIOException", handler=3),
                dict(begin=1, end=2, type=IO, handler=4)],
                units=[dict(op="assign", lhs=local("before"), rhs=field), call("middle"),
                       dict(op="return", arg=field), dict(op="return", arg=field),
                       dict(op="return", arg=field)]),
            "middle": dict(result="void", traps=[], units=[call("leaf"), dict(op="return")]),
            "leaf": dict(result="void", traps=[], units=[call("io"), dict(op="return")]),
        }
        return [s for s in m.run("root") if check(s.conditions, s.symbols, 2000) != "INFEASIBLE"]

    def test_exception_write_precedes_catch_and_isolated_from_normal_and_sibling(self):
        paths = self.execute({TIMEOUT: {"Demo.enabled": dict(sort="BOOL", value=False)}})
        self.assertEqual(len(paths), 3)
        by_pc = {s.pc: s for s in paths}
        self.assertEqual(set(by_pc), {2, 3, 4})
        for pc, s in by_pc.items():
            self.assertFalse(s.stack or s.limits)
            self.assertEqual(s.locals["before"]["op"], "var")
            self.assertEqual(s.effects[-1]["value"], boolean(pc != 3))
            self.assertEqual(bool(s.fault_updates), pc == 3)
        self.assertEqual(by_pc[3].trace[-2:], (("leaf", 0), ("root", 3)))
        self.assertEqual(by_pc[3].caught["type_name"], TIMEOUT)
        self.assertEqual(by_pc[4].caught["type_name"], IO)
        timeout = instance(dict(op="var", name="z_0"), TIMEOUT)
        self.assertEqual(check([*by_pc[4].conditions, timeout], by_pc[4].symbols, 2000), "INFEASIBLE")

    def test_exclusive_end_and_uncaught_exception(self):
        paths = self.execute({}, [dict(begin=0, end=1, type=IO, handler=4)])
        escaped = [s for s in paths if "exception_exit" in s.hits]
        self.assertEqual({s.effects[-1]["exception"] for s in escaped}, {IO, TIMEOUT})
        self.assertTrue(all(not s.stack for s in escaped))

    def test_first_matching_handler_wins(self):
        paths = self.execute({}, [dict(begin=1, end=2, type=k, handler=i)
                                  for k, i in ((IO, 4), (TIMEOUT, 3))])
        self.assertEqual([s.pc for s in paths if s.caught], [4, 4])

    def test_bad_write_never_masquerades_as_a_normal_catch(self):
        for bad in (dict(sort="BOOL", value=0), dict(sort="BV32", value=7)):
            paths = self.execute({TIMEOUT: {"Demo.enabled": bad}})
            self.assertEqual(sum("INVALID_FAULT_UPDATE" in s.limits for s in paths), 1)
            self.assertFalse(any(s.pc == 3 and not s.limits for s in paths))
