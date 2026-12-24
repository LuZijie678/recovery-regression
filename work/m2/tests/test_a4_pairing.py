"""A4 regression tests for pairing, narrow reuse and per-goal provenance."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

M2 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M2))

from solver import joint_solver as joint
from solver.contracts import load_json_auto, validate_test_goals
from solver.fault_model import align_injection_points, classify_injection_points
from solver.harness_verifier import backfill_verifications

HOOK = dict(logical="L1", attempt=1, stage="READ_RESP",
            boundary_candidates=["after_request_body_read"], fault_outcome_symbol="z_ex")
BASE = load_json_auto(M2 / "fixtures/path_summaries_min.json")
STATES = load_json_auto(M2 / "fixtures/runtime_states_min.json")


def case(index=0, copies=1):
    """Keep only a selected fixture change, with distinct IDs on repeated paths."""
    doc = deepcopy(BASE)
    for side in ("old", "new"):
        anchor = doc["sides"][side]["anchors"][index]
        path, = anchor["paths"]
        anchor["paths"] = [dict(deepcopy(path), path_id=f"{side}-{i}") for i in range(copies)]
        doc["sides"][side]["anchors"] = [anchor]
    return doc


def paths(doc, side):
    return doc["sides"][side]["anchors"][0]["paths"]


def solve(doc, **kwargs):
    return joint.solve_path_summaries(doc, STATES, enable_fallback_enum=False, **kwargs)


class TestAlignment(unittest.TestCase):
    def test_all_miss_reasons_preserve_path_ids_and_are_not_unsat(self):
        for expected, old, new in (
            ("BOTH_NO_HOOK", [], []),
            ("OLD_NO_HOOK", [], [HOOK]),
            ("NEW_NO_HOOK", [HOOK], []),
            ("INVALID_COORDINATE", [dict(HOOK, attempt=True)], [HOOK]),
            ("INVALID_COORDINATE", [HOOK], [dict(HOOK, logical=" ")]),
            ("ATTEMPT_OUT_OF_BOUNDS", [HOOK], [dict(HOOK, attempt=4)]),
            ("ATTEMPT_OUT_OF_BOUNDS", [dict(HOOK, attempt=0)], [HOOK]),
            ("LOGICAL_MISMATCH", [dict(HOOK, logical="L0")], [HOOK]),
            ("ATTEMPT_MISMATCH", [HOOK], [dict(HOOK, attempt=2)]),
            ("NO_BOUNDARY", [dict(HOOK, boundary_candidates=[])], [HOOK]),
            ("BOUNDARY_MISMATCH", [HOOK], [dict(HOOK, boundary_candidates=["during_connect"])]),
        ):
            with self.subTest(expected=expected, old=old, new=new):
                d = case()
                paths(d, "old")[0]["injection_hooks"] = old
                paths(d, "new")[0]["injection_hooks"] = new
                result = solve(d)
                self.assertEqual(validate_test_goals(result), [])
                g, = result["goals"]
                diag, = [r for r in result["diagnostics"] if r["code"] == "NO_CORRESPONDENCE"]
                self.assertEqual(g["no_correspondence_reason"], expected)
                self.assertEqual(diag["reason"], expected)
                for row in (g, diag):
                    self.assertEqual((row["old_path_id"], row["new_path_id"]), ("old-0", "new-0"))
                self.assertEqual(g["solver_status"], "NOT_SOLVED")
                self.assertIsNone(g["fault_plan"])
                self.assertIsNone(g["injection_point"])
                self.assertEqual(result["pairing"]["solver_runs"], 0)
                counts = result["summary"]["no_correspondence_by_reason"]
                self.assertEqual(sum(counts.values()), 1)
                self.assertEqual(counts[expected], 1)

    def test_multiple_hooks_use_deepest_match_and_keep_symbol_pairs(self):
        disjoint = dict(HOOK, boundary_candidates=["during_connect"])
        unrelated = dict(HOOK, logical="L0")
        other = dict(HOOK, attempt=2)
        self.assertEqual(classify_injection_points([HOOK], [unrelated, other, disjoint]),
                         ([], "BOUNDARY_MISMATCH"))
        h = dict(HOOK, fault_outcome_symbol="other")
        points, reason = classify_injection_points([HOOK, HOOK, h], [other, disjoint, HOOK])
        self.assertIsNone(reason)
        self.assertEqual([p.old_fault_symbol for p in points], ["z_ex", "other"])
        self.assertEqual([p.new_fault_symbol for p in points], ["z_ex", "z_ex"])

    def test_omitted_boundary_uses_stage_defaults_and_respects_order(self):
        points = align_injection_points([{"stage": "SEND_REQ"}], [{"stage": "READ_RESP"}])
        self.assertEqual([p.boundary for p in points], ["request_received", "after_request_body_read"])
        self.assertTrue(all((p.logical, p.attempt) == ("L1", 1) for p in points))

    def test_legacy_goals_backfill_and_reason_validation(self):
        result = solve(case(index=4))
        g, = result["goals"]
        self.assertEqual(g["no_correspondence_reason"], "BOUNDARY_MISMATCH")
        with patch.dict(g, no_correspondence_reason="something_else"):
            self.assertTrue(validate_test_goals(result))
        del g["no_correspondence_reason"]
        self.assertEqual(validate_test_goals(result), [])
        backfill_verifications(result, {})
        self.assertEqual(result["summary"]["no_correspondence_by_reason"]["UNSPECIFIED"], 1)
        sat = solve(case())
        sat["goals"][0]["no_correspondence_reason"] = "OLD_NO_HOOK"
        self.assertTrue(validate_test_goals(sat))


class TestPairing(unittest.TestCase):
    def test_index_agrees_with_nested_join_order_for_duplicates_and_unmatched(self):
        def anchor(aid, cids):
            return dict(anchor_id=aid, related_change_ids=cids)
        old = [anchor("k", [3, 2, 2]), anchor(None, [7]), anchor("other", [])]
        new = [anchor("k", []), anchor("k", [2, 3]), anchor("x", [7, 2]), anchor(None, [])]
        pairs, unmatched = joint._pair_anchors(old, new)
        expect = [(a, b) for a in old for b in new if
                  (a["anchor_id"] and a["anchor_id"] == b["anchor_id"])
                  or set(a["related_change_ids"]) & set(b["related_change_ids"])]
        self.assertEqual(pairs, expect)
        self.assertEqual(unmatched, [("OLD", old[2]), ("NEW", new[3])])

    def test_duplicate_paths_share_solver_work_but_not_output_objects(self):
        d = case(copies=2)
        with patch.object(joint, "compare_observed_effects", wraps=joint.compare_observed_effects) as diffs, \
             patch.object(joint, "classify_injection_points", wraps=joint.classify_injection_points) as align, \
             patch.object(joint, "_solve_aligned_pair", wraps=joint._solve_aligned_pair) as solver:
            result = solve(d)
        self.assertEqual((diffs.call_count, align.call_count, solver.call_count), (1, 1, 1))
        stats = result["pairing"]
        self.assertEqual((stats["aligned_pairs"], stats["solver_cache_hits"]), (4, 3))
        self.assertEqual(result["summary"]["sat_count"], 4)
        goals = result["goals"]
        self.assertEqual([g["goal_id"] for g in goals], [f"G{i:04}" for i in range(1, 5)])
        self.assertEqual([(g["old_path_id"], g["new_path_id"]) for g in goals],
                         [(f"old-{i}", f"new-{j}") for i in range(2) for j in range(2)])
        goals[1]["fault_plan"]["delay_ms"] = 7
        goals[1]["observed_difference"]["target"] = "changed"
        self.assertEqual(goals[2]["fault_plan"]["delay_ms"], 1000)
        self.assertEqual(goals[2]["observed_difference"]["target"], "server_requests")
        backfill_verifications(result, {"G0003": dict(
            executed=True, injection_activated=True, observed_diff_matched=True)})
        self.assertEqual(result["pairing"], stats)
        self.assertEqual(result["summary"]["sat_unexecuted_count"], 3)
        self.assertNotIn("verification", goals[0])

    def test_caches_cannot_cross_snapshot_or_solve_boundaries(self):
        d = case(copies=2)
        self.assertEqual(solve(d)["summary"]["sat_count"], 4)
        other = deepcopy(STATES)
        for state in other["states"]:
            for binding in state["bindings"]:
                if binding["field_name"] == "client.retryOnConnectionFailure":
                    binding["value"] = False
        result = joint.solve_path_summaries(d, other, enable_fallback_enum=False)
        self.assertEqual(result["summary"]["unsat_count"], 4)
        self.assertEqual(result["pairing"]["solver_runs"], 1)

    def test_duplicate_across_anchors_keeps_each_plan_and_original_order(self):
        d = case()
        anchors = d["sides"]["new"]["anchors"]
        anchors.append(deepcopy(anchors[0]))
        anchors[1]["paths"][0]["path_id"] = "another-anchor"
        plans = [dict(solver_status="SAT", fault_plan={"delay_ms": n}) for n in (1000, 1500)]
        with patch.object(joint, "_solve_aligned_pair", return_value=plans) as solver:
            out = solve(d)
        self.assertEqual(solver.call_count, 1)
        self.assertEqual([(g["goal_id"], g["new_path_id"], g["fault_plan"]["delay_ms"])
                          for g in out["goals"]], [
            ("G0001", "new-0", 1000), ("G0002", "new-0", 1500),
            ("G0003", "another-anchor", 1000), ("G0004", "another-anchor", 1500),
        ])

    def test_solver_diagnostics_are_attributed_to_each_original_pair(self):
        d = case(copies=2)
        for side in ("old", "new"):
            for p in paths(d, side):
                p["injection_hooks"][0]["boundary_candidates"] = ["unmodeled_boundary"]
        out = solve(d)
        misses = [r for r in out["diagnostics"] if r["code"] == "FAULT_MODEL_MISSING"]
        self.assertEqual(out["pairing"]["solver_cache_hits"], 0)
        self.assertEqual([(m["old_path_id"], m["new_path_id"]) for m in misses],
                         [(f"old-{i}", f"new-{j}") for i in range(2) for j in range(2)])
        self.assertEqual(out["summary"]["no_correspondence_count"], 0)

    def test_equal_effects_do_not_hide_different_constraints_hooks_or_feasibility(self):
        d = case(copies=2)
        p = paths(d, "old")[1]
        p["path_condition"].append(dict(op="const", sort="BOOL", value=False))
        out = solve(d)
        self.assertEqual([g["solver_status"] for g in out["goals"]], ["SAT", "SAT", "UNSAT", "UNSAT"])
        self.assertEqual(out["pairing"]["solver_runs"], 2)
        p["path_condition"].pop()
        p["injection_hooks"][0]["attempt"] = 2
        self.assertEqual(solve(d)["summary"]["no_correspondence_by_reason"]["ATTEMPT_MISMATCH"], 2)
        p["injection_hooks"] = []
        p["feasibility"] = "INFEASIBLE"
        out = solve(d)
        self.assertEqual(out["pairing"]["single_side_infeasible_pairs"], 2)
        self.assertEqual(out["summary"]["no_correspondence_count"], 0)
        self.assertEqual(out["summary"]["unsat_count"], 2)

    def test_same_effect_with_distinct_trace_or_symbol_stays_separate(self):
        d = case(copies=2)
        paths(d, "old")[1]["jimple_nodes"] = [17, 19]
        paths(d, "new")[1]["symbols"][0]["origin"] = "other"
        self.assertEqual(solve(d)["pairing"]["solver_runs"], 4)

    def test_uncertain_and_diagnostic_results_are_not_reused(self):
        out = solve(case(index=3, copies=2))
        self.assertEqual(out["summary"]["unknown_count"], 4)
        self.assertEqual(out["pairing"]["solver_runs"], 4)
        for status in ("TIMEOUT", "UNKNOWN"):
            with patch.object(joint, "_solve_aligned_pair",
                              side_effect=lambda *a, **kw: [dict(solver_status=status)]) as mock:
                out = solve(case(copies=2))
                self.assertEqual(mock.call_count, 4)
                self.assertEqual(out["pairing"]["solver_cache_hits"], 0)

    def test_no_correspondence_is_retained_across_limits_and_fallback(self):
        d = case(index=4, copies=3)
        for side in ("old", "new"):
            a = d["sides"][side]["anchors"][0]
            a.update(exploration_status="PARTIAL_BOUNDED", stage_candidates=[{"stage": "CONNECT"}])
        out = joint.solve_path_summaries(d, STATES, bounds_override={"max_paths_per_anchor": 2})
        self.assertEqual(out["pairing"]["path_pairs"], 4)
        self.assertEqual(out["pairing"]["alignment_checks"], 1)
        self.assertEqual(out["summary"]["no_correspondence_by_reason"]["BOUNDARY_MISMATCH"], 4)
        fallback = [g for g in out["goals"] if g["generation_source"] == "FALLBACK_ENUM"]
        self.assertTrue(fallback)
        self.assertTrue(all("no_correspondence_reason" not in g for g in fallback))
        self.assertEqual(validate_test_goals(out), [])
        backfill_verifications(out, {})
        self.assertEqual(out["summary"]["no_correspondence_count"], 4)

    def test_identical_effects_skip_alignment_and_empty_side_still_gets_fallback(self):
        d = case()
        paths(d, "new")[0]["observed_effects"] = deepcopy(paths(d, "old")[0]["observed_effects"])
        out = solve(d)
        self.assertEqual(out["pairing"]["same_effect_pairs"], 1)
        self.assertEqual(out["pairing"]["alignment_checks"], 0)
        self.assertFalse(out["goals"])
        d["sides"]["old"]["anchors"][0].update(
            paths=[], exploration_status="UNSUPPORTED", stage_candidates=[{"stage": "CONNECT"}])
        self.assertGreater(joint.solve_path_summaries(d, STATES)["summary"]["fallback_enum_count"], 0)


if __name__ == "__main__":
    unittest.main()
