"""Z3 cross-version joint constraint solver and controlled fallback enumerator for M2 Part A.

Solves:
  PC_0(u, s_0, z_0) ∧ PC_1(u, s_1, z_1) ∧ DifferentObservedBehavior(π_0, π_1)
  ∧ R_0(s_0, F, z_0) ∧ R_1(s_1, F, z_1) ∧ SameInjectionPoint
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from functools import cached_property
from typing import Any

import z3

from .contracts import (
    NO_CORRESPONDENCE_REASONS,
    SCHEMA_VERSION,
    normalize_bounds,
    sha256_json,
)
from .expr_z3 import SymbolEntry, Z3ContextEnv
from .fault_model import (
    AlignedInjectionPoint,
    FaultCandidateVars,
    STAGE_DEFAULT_BOUNDARIES,
    classify_injection_points,
    build_fault_relation_z3,
    candidate_faults_for_boundary,
    fault_category_for,
    materialize_fault_plan,
)

# Effect normalization & observable difference classification
EFFECT_KIND_PRIORITY = (
    ("CALL_AUTHENTICATOR", "AUTHENTICATOR_CHOICE"),
    ("SEND_REQUEST", "RETRY_COUNT"),
    ("THROW_ESCAPE", "EXCEPTION_PROPAGATION"),
    ("RESOURCE_OP", "RESOURCE_RELEASE"),
    ("RETURN_VALUE", "RETURN_VALUE_DIFF"),
)


def _normalize_effect(eff: dict[str, Any]) -> tuple[str, tuple[tuple[str, Any], ...]]:
    kind = str(eff.get("kind") or eff.get("type") or "UNKNOWN")
    items: list[tuple[str, Any]] = []
    for k in sorted(eff.keys()):
        if k in ("kind", "type", "site", "line", "jimple_node"):
            continue
        v = eff[k]
        if isinstance(v, (dict, list)):
            v = sha256_json(v)
        items.append((k, v))
    return (kind, tuple(items))


def _send_request_unit_and_values(
    old_raw: list[dict[str, Any]],
    new_raw: list[dict[str, Any]],
) -> tuple[str, int, int, str]:
    """Determine RETRY_COUNT unit ('total_sends' vs 'additional_sends') and values.

    If observed_effects include attempt 1 (full-flow path summaries), counts represent
    total_sends on the logical request. If all recorded SEND_REQUEST effects have
    attempt > 1 (recovery-local path summaries where attempt 1 already occurred before
    the injected fault), counts represent additional_sends after the fault.
    """
    all_sends = old_raw + new_raw
    logical = "L1"
    for e in all_sends:
        if e.get("logical"):
            logical = str(e["logical"])
            break
    attempts = [
        int(e["attempt"])
        for e in all_sends
        if isinstance(e.get("attempt"), int) and not isinstance(e.get("attempt"), bool)
    ]
    if attempts and min(attempts) > 1:
        unit = "additional_sends"
    elif not attempts and (len(old_raw) == 0 or len(new_raw) == 0):
        unit = "additional_sends"
    else:
        unit = "total_sends"
    return unit, len(old_raw), len(new_raw), logical


def compare_observed_effects(
    old_effects: list[dict[str, Any]],
    new_effects: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Determine whether two paths exhibit DifferentObservedBehavior(π_0, π_1).

    Returns a structured observed_difference dict with category, target, unit,
    old_value, new_value, and description, or None if identical.
    """
    old_by_kind: dict[str, list[tuple[str, tuple[tuple[str, Any], ...]]]] = {}
    new_by_kind: dict[str, list[tuple[str, tuple[tuple[str, Any], ...]]]] = {}
    old_raw_by_kind: dict[str, list[dict[str, Any]]] = {}
    new_raw_by_kind: dict[str, list[dict[str, Any]]] = {}
    for e in old_effects:
        norm = _normalize_effect(e)
        old_by_kind.setdefault(norm[0], []).append(norm)
        old_raw_by_kind.setdefault(norm[0], []).append(e)
    for e in new_effects:
        norm = _normalize_effect(e)
        new_by_kind.setdefault(norm[0], []).append(norm)
        new_raw_by_kind.setdefault(norm[0], []).append(e)

    for kind, category in EFFECT_KIND_PRIORITY:
        o_list = old_by_kind.get(kind, [])
        n_list = new_by_kind.get(kind, [])
        if o_list != n_list:
            o_raw = old_raw_by_kind.get(kind, [])
            n_raw = new_raw_by_kind.get(kind, [])
            if kind == "SEND_REQUEST":
                unit, o_val, n_val, logical = _send_request_unit_and_values(o_raw, n_raw)
                return {
                    "category": category,
                    "target": "server_requests",
                    "logical": logical,
                    "unit": unit,
                    "old_value": o_val,
                    "new_value": n_val,
                    "description": f"SEND_REQUEST ({unit}) differs: old={o_val} vs new={n_val}",
                }
            if kind == "CALL_AUTHENTICATOR":
                o_auth = [
                    str(e.get("target") or e.get("authenticator") or dict(x[1]))
                    for e, x in zip(o_raw, o_list)
                ]
                n_auth = [
                    str(e.get("target") or e.get("authenticator") or dict(x[1]))
                    for e, x in zip(n_raw, n_list)
                ]
                return {
                    "category": category,
                    "target": "authenticator",
                    "unit": "authenticator_sequence",
                    "old_value": o_auth,
                    "new_value": n_auth,
                    "description": f"CALL_AUTHENTICATOR differs: old={o_auth} vs new={n_auth}",
                }
            if kind == "THROW_ESCAPE":
                # Both paths escape. Prefer a specifically instrumented resource
                # difference to internal exception types a client may wrap.
                old_ops = old_raw_by_kind.get("RESOURCE_OP", [])
                new_ops = new_raw_by_kind.get("RESOURCE_OP", [])
                if (o_list and n_list and old_ops and new_ops
                        and all(e.get("instrumented") for e in old_ops + new_ops)
                        and [e.get("action") for e in old_ops] != [e.get("action") for e in new_ops]):
                    continue
                o_ex = [
                    str(e.get("exception") or dict(x[1]))
                    for e, x in zip(o_raw, o_list)
                ]
                n_ex = [
                    str(e.get("exception") or dict(x[1]))
                    for e, x in zip(n_raw, n_list)
                ]
                return {
                    "category": category,
                    "target": "client_exception",
                    "unit": "exception_types",
                    "old_value": o_ex,
                    "new_value": n_ex,
                    "description": f"THROW_ESCAPE differs: old={o_ex} vs new={n_ex}",
                }
            if kind == "RESOURCE_OP":
                o_res = [
                    str(e.get("action") or dict(x[1]))
                    for e, x in zip(o_raw, o_list)
                ]
                n_res = [
                    str(e.get("action") or dict(x[1]))
                    for e, x in zip(n_raw, n_list)
                ]
                return {
                    "category": category,
                    "target": "resource_op",
                    "unit": "resource_actions",
                    "old_value": o_res,
                    "new_value": n_res,
                    "description": f"RESOURCE_OP differs: old={o_res} vs new={n_res}",
                }
            o_ret = [dict(x[1]) for x in o_list]
            n_ret = [dict(x[1]) for x in n_list]
            return {
                "category": category,
                "target": "return_value",
                "unit": "value",
                "old_value": o_ret,
                "new_value": n_ret,
                "description": f"RETURN_VALUE differs: old={o_ret} vs new={n_ret}",
            }

    # Catch any other custom effect kinds
    all_old = sorted(_normalize_effect(e) for e in old_effects)
    all_new = sorted(_normalize_effect(e) for e in new_effects)
    if all_old != all_new:
        return {
            "category": "OBSERVED_EFFECT_DIFF",
            "target": "observed_effects",
            "unit": "effect_count",
            "old_value": len(all_old),
            "new_value": len(all_new),
            "description": f"Observed effects differ: old_count={len(all_old)}, new_count={len(all_new)}",
        }
    return None


StateIndex = dict[tuple[str, str, int, str], list[dict[str, Any]]]


def _index_runtime_states(runtime_states: dict[str, Any] | None) -> StateIndex:
    """Never pool different logical requests, retries, stages, or sides."""
    index: StateIndex = {}
    for row in (runtime_states or {}).get("states", []):
        if type(row.get("attempt")) is not int or row["attempt"] < 0:
            continue
        key = (row["side"], row["logical"], row["attempt"], row["stage"])
        index.setdefault(key, []).extend(
            dict(b, capture_location=row.get("capture_location")) for b in row["bindings"]
        )
    return index


def _send_bindings(index: StateIndex, side: str, point: AlignedInjectionPoint, field: str):
    # Legacy C1 fixtures declare bare fields relative to sendRequest. New B
    # summaries already carry coordinate-qualified STATE predicates in the PC.
    key = (side, point.logical, point.attempt, "SEND_REQ")
    hits = []
    for b in index.get(key, ()):
        site = b.get("capture_location") or {}
        if (site.get("method_name") != "sendRequest" or site.get("descriptor") != "()V"
                or b.get("field_name") != field or b.get("origin") != "THIS_FIELD"
                or b.get("observation_only")):
            continue
        if field in ("client.retryOnConnectionFailure", "client.readTimeout", "userRequest.method"):
            owner = "Request" if field == "userRequest.method" else "OkHttpClient"
            if not any(site.get("class_name") == pkg + ".internal.http.HttpEngine"
                       and b.get("owner_class") == pkg + "." + owner
                       for pkg in ("com.squareup.okhttp", "okhttp3")):
                continue
        hits.append(b)
    return hits


def _ground_state_symbol_z3(
    env: Z3ContextEnv,
    entry: SymbolEntry,
    binding: dict[str, Any],
) -> tuple[list[z3.BoolRef], str | None]:
    """Convert a runtime binding into Z3 equality constraints for a STATE symbol."""
    kind = binding.get("value_kind")
    val = binding.get("value")
    constraints: list[z3.BoolRef] = []

    if kind == "UNKNOWN":
        return constraints, f"RUNTIME_STATE_UNKNOWN:{binding.get('field_name')}"

    if entry.sort == "BOOL" and kind == "BOOL":
        constraints.append(entry.z3_var == z3.BoolVal(bool(val)))
    elif entry.sort == "BV32" and kind in ("INT", "LONG"):
        constraints.append(entry.z3_var == z3.BitVecVal(int(val), 32))
    elif entry.sort == "BV64" and kind in ("INT", "LONG"):
        constraints.append(entry.z3_var == z3.BitVecVal(int(val), 64))
    elif entry.sort == "FINITE_STRING":
        if kind == "NULL" or val is None:
            constraints.append(entry.z3_var == z3.IntVal(0))
        elif kind == "STRING_CONST":
            constraints.append(entry.z3_var == z3.IntVal(env.strings.intern(str(val))))
    elif entry.sort == "TYPE":
        if kind == "NULL" or val is None:
            constraints.append(entry.z3_var == z3.IntVal(0))
        elif kind in ("RUNTIME_TYPE", "NON_NULL_REF"):
            constraints.append(entry.z3_var == z3.IntVal(env.types.register(str(val))))
    elif entry.sort == "REF_NULLABLE":
        if kind == "NULL":
            constraints.append(entry.z3_var == z3.BitVecVal(0, 32))
        elif kind in ("NON_NULL_REF", "RUNTIME_TYPE"):
            # Concrete non-null object; preserve per-side isolation (never compare addresses).
            constraints.append(entry.z3_var != z3.BitVecVal(0, 32))
            if entry.type_var is not None and isinstance(val, str) and val:
                constraints.append(entry.type_var == z3.IntVal(env.types.register(val)))
    return constraints, None


def _extract_setup_hints(
    shared_inputs: dict[str, Any],
    old_bindings: list[dict[str, Any]],
    new_bindings: list[dict[str, Any]],
    fault_plan: dict[str, Any] | None,
) -> list[str]:
    hints: list[str] = []
    seen: set[str] = set()

    def add(h: str) -> None:
        if h not in seen:
            seen.add(h)
            hints.append(h)

    if fault_plan and fault_plan.get("fault_type") == "reply_status" and fault_plan.get("status") == 407:
        add("configure_http_proxy")
        add("configure_proxy_authenticator")
    if fault_plan and fault_plan.get("fault_type") == "withhold_response":
        add("seed_keepalive_connection_pool")
        if "read_timeout_ms" in shared_inputs:
            add(f"set_read_timeout_ms={shared_inputs['read_timeout_ms']}")
    for k, v in sorted(shared_inputs.items()):
        low = k.lower()
        if "proxy" in low and v:
            add("configure_http_proxy")
        elif "retry" in low:
            add(f"retry_on_connection_failure={v}")
        elif "method" in low and isinstance(v, str):
            add(f"http_method={v}")
        elif "timeout" in low and isinstance(v, int):
            add(f"{k}={v}")

    for b in old_bindings + new_bindings:
        fname = str(b.get("field_name", ""))
        val = b.get("value")
        kind = b.get("value_kind")
        if fname.endswith("retryOnConnectionFailure") and kind == "BOOL":
            add(f"retry_on_connection_failure={val}")
        elif fname.endswith("proxy") and kind == "NON_NULL_REF":
            add("configure_http_proxy")
        elif fname.endswith("proxyAuthenticator") and kind == "NON_NULL_REF":
            add("configure_proxy_authenticator")
    return hints


def _pair_anchors(
    old_anchors: list[dict[str, Any]],
    new_anchors: list[dict[str, Any]],
) -> tuple[
    list[tuple[dict[str, Any], dict[str, Any]]],
    list[tuple[str, dict[str, Any]]],
]:
    """Pair OLD and NEW anchors by shared related_change_ids or anchor_id."""
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    matched_old: set[int] = set()
    matched_new: set[int] = set()

    by_change = defaultdict(set)
    by_id = defaultdict(set)
    for ni, na in enumerate(new_anchors):
        for cid in na.get("related_change_ids") or ():
            by_change[cid].add(ni)
        if na.get("anchor_id"):
            by_id[na["anchor_id"]].add(ni)

    for oi, oa in enumerate(old_anchors):
        matches = set(by_id.get(oa.get("anchor_id"), ()))
        for cid in oa.get("related_change_ids") or ():
            matches.update(by_change.get(cid, ()))
        if matches:
            matched_old.add(oi)
            matched_new.update(matches)
            # Each index appears once even when several changes and the ID match.
            # NEW input order keeps goal IDs and the fallback budget stable.
            pairs.extend((oa, new_anchors[ni]) for ni in sorted(matches))

    unmatched: list[tuple[str, dict[str, Any]]] = []
    for oi, oa in enumerate(old_anchors):
        if oi not in matched_old:
            unmatched.append(("OLD", oa))
    for ni, na in enumerate(new_anchors):
        if ni not in matched_new:
            unmatched.append(("NEW", na))
    return pairs, unmatched


def _is_timeout_symbol(entry: SymbolEntry) -> bool:
    low = (entry.name + " " + entry.origin).lower()
    return entry.sort in ("BV32", "BV64") and ("read_timeout" in low or "readtimeout" in low)


def _captured_read_timeout_ms(state_index: StateIndex, point: AlignedInjectionPoint) -> int | None:
    """Use a common bound only with one valid, positive observation per side."""
    vals = []
    for side in ("OLD", "NEW"):
        hits = _send_bindings(state_index, side, point, "client.readTimeout")
        if len(hits) != 1 or hits[0].get("value_kind") not in ("INT", "LONG"):
            return None
        value = hits[0].get("value")
        if type(value) is not int or value <= 0:
            return None
        vals.append(value)
    return max(vals)


def _refine_compact_withhold_model(
    solver: z3.Solver,
    fault: FaultCandidateVars,
    timeout_entries: list[SymbolEntry],
    captured_rt: int | None,
    fallback_model: z3.ModelRef,
) -> z3.ModelRef:
    """Prefer a compact delay_ms aligned with captured readTimeout while preserving completeness."""
    if fault.fault_type != "withhold_response" or fault.delay_ms_var is None:
        return fallback_model
    delay = fault.delay_ms_var
    pref_rt = captured_rt if (captured_rt is not None and captured_rt > 0) else 250
    input_timeouts = [e for e in timeout_entries if e.role == "INPUT"]

    # Attempt 1: align controllable readTimeout inputs to captured_rt and set compact delay = rt + 750
    solver.push()
    for e in input_timeouts:
        w = e.z3_var.size()
        solver.add(e.z3_var == z3.BitVecVal(pref_rt, w))
    if input_timeouts:
        first_t = input_timeouts[0].z3_var
        if first_t.size() == 64:
            solver.add(z3.SignExt(32, delay) == first_t + z3.BitVecVal(750, 64))
        else:
            solver.add(delay == first_t + z3.BitVecVal(750, 32))
    else:
        solver.add(delay == z3.BitVecVal(max(1000, pref_rt + 750), 32))
    if solver.check() == z3.sat:
        refined = solver.model()
        solver.pop()
        return refined
    solver.pop()

    # Attempt 2: keep path's own timeout constraint, only tighten delay = timeout + 750
    if timeout_entries:
        solver.push()
        first_t = timeout_entries[0].z3_var
        if first_t.size() == 64:
            solver.add(z3.SignExt(32, delay) == first_t + z3.BitVecVal(750, 64))
        else:
            solver.add(delay == first_t + z3.BitVecVal(750, 32))
        if solver.check() == z3.sat:
            refined = solver.model()
            solver.pop()
            return refined
        solver.pop()

    return fallback_model


def _solve_aligned_pair(
    old_path: dict[str, Any],
    new_path: dict[str, Any],
    aligned_points: list[AlignedInjectionPoint],
    state_index: StateIndex,
    bounds: dict[str, int],
    diagnostics: list[dict[str, Any]],
    *,
    include_reserved_faults: bool = False,
) -> list[dict[str, Any]]:
    """Solve aligned paths. The caller assigns each original pair its own goal IDs."""
    results: list[dict[str, Any]] = []
    old_pid = str(old_path.get("path_id", "old_unknown"))
    new_pid = str(new_path.get("path_id", "new_unknown"))

    # Build Z3 environment and translate PC_0 and PC_1 once for this path pair
    env = Z3ContextEnv()
    old_name_map: dict[str, str] = {}
    new_name_map: dict[str, str] = {}
    shared_input_entries: dict[str, SymbolEntry] = {}
    old_fault_entries: list[SymbolEntry] = []
    new_fault_entries: list[SymbolEntry] = []
    old_timeout_entries: list[SymbolEntry] = []
    new_timeout_entries: list[SymbolEntry] = []
    old_state_entries: list[SymbolEntry] = []
    new_state_entries: list[SymbolEntry] = []

    for side_label, path_obj, name_map, f_list, t_list, s_list in (
        ("OLD", old_path, old_name_map, old_fault_entries, old_timeout_entries, old_state_entries),
        ("NEW", new_path, new_name_map, new_fault_entries, new_timeout_entries, new_state_entries),
    ):
        prefix = "old__" if side_label == "OLD" else "new__"
        for sym in path_obj.get("symbols") or []:
            raw_name = str(sym["name"])
            role = str(sym.get("role", "INTERNAL"))
            sort = str(sym.get("sort", "BV32"))
            origin = str(sym.get("origin", ""))
            z3_name = raw_name if role == "INPUT" else f"{prefix}{raw_name}"
            name_map[raw_name] = z3_name
            entry = env.declare_symbol(
                z3_name,
                sort,
                role=role,
                origin=origin,
                side=None if role == "INPUT" else side_label,
            )
            if role == "INPUT":
                shared_input_entries[raw_name] = entry
                if _is_timeout_symbol(entry):
                    t_list.append(entry)
            elif role == "FAULT_OUTCOME":
                f_list.append(entry)
            elif role == "STATE":
                field = sym.get("field_path")
                if not (field and origin.startswith(field + "@")):
                    s_list.append(entry)
                if _is_timeout_symbol(entry):
                    t_list.append(entry)

    # Translate PC_0 and PC_1
    base_constraints: list[z3.BoolRef] = []
    unknown_nodes: list[dict[str, Any]] = []
    unsupported_ops: list[dict[str, Any]] = []

    for path_obj, name_map in ((old_path, old_name_map), (new_path, new_name_map)):
        for cond in path_obj.get("path_condition") or []:
            tr = env.translate_expr(cond, name_map)
            if tr.expr is not None:
                base_constraints.append(tr.expr)
            unknown_nodes.extend(tr.unknown_nodes)
            unsupported_ops.extend(tr.unsupported_ops)

    path_unknown = bool(
        unknown_nodes
        or unsupported_ops
        or old_path.get("feasibility") == "UNKNOWN"
        or new_path.get("feasibility") == "UNKNOWN"
    )

    if unknown_nodes or unsupported_ops:
        diagnostics.append(
            {
                "code": "CONSERVATIVE_UNKNOWN_EXPR",
                "old_path_id": old_pid,
                "new_path_id": new_pid,
                "message": (
                    f"Path pair ({old_pid}, {new_pid}) contains unknown/unsupported AST nodes; "
                    "SAT will be downgraded conservatively to UNKNOWN."
                ),
                "unknown_nodes": unknown_nodes,
                "unsupported_ops": unsupported_ops,
            }
        )

    # Solve across each aligned injection point and compatible physical fault F
    solver = z3.Solver()
    solver.set("timeout", int(bounds["smt_timeout_ms"]))
    for c in base_constraints:
        solver.add(c)

    found_sat = False
    best_non_sat_status: str | None = None
    best_non_sat_point: AlignedInjectionPoint | None = None
    best_non_sat_fault: FaultCandidateVars | None = None

    for point in aligned_points:
        fault_cands = candidate_faults_for_boundary(
            point.boundary,
            include_reserved=include_reserved_faults,
        )
        if not fault_cands:
            diagnostics.append(
                {
                    "code": "FAULT_MODEL_MISSING",
                    "message": f"No fault model available for boundary '{point.boundary}'",
                    "old_path_id": old_pid,
                    "new_path_id": new_pid,
                }
            )
            continue

        # Scope fault entries to the hook's declared symbol if specified, else all side FAULT_OUTCOME symbols
        o_f_entries = _filter_fault_entries(old_fault_entries, point.old_fault_symbol, "old__")
        n_f_entries = _filter_fault_entries(new_fault_entries, point.new_fault_symbol, "new__")
        has_conservative_unknown = path_unknown
        used_old_bindings, used_new_bindings = [], []
        point_constraints = []
        for side, entries, used in (("OLD", old_state_entries, used_old_bindings),
                                    ("NEW", new_state_entries, used_new_bindings)):
            for entry in entries:
                hits = _send_bindings(state_index, side, point, entry.origin)
                if len(hits) == 1:
                    constraints, warning = _ground_state_symbol_z3(env, entry, hits[0])
                    if constraints and not warning:
                        used.append(hits[0])
                        point_constraints.extend(constraints)
                        continue
                    code = "RUNTIME_STATE_UNKNOWN"
                else:
                    code = "STATE_AMBIGUOUS" if hits else "STATE_MISSING"
                has_conservative_unknown = True
                diagnostics.append(dict(code=code, side=side, logical=point.logical,
                                        attempt=point.attempt, stage="SEND_REQ",
                                        field_name=entry.origin, old_path_id=old_pid, new_path_id=new_pid,
                                        message=f"No unique usable sendRequest binding for {entry.origin}"))
        captured_rt = _captured_read_timeout_ms(state_index, point)
        all_timeout_entries = list(
            {e.name: e for e in (old_timeout_entries + new_timeout_entries)}.values()
        )

        for fault in fault_cands:
            uncertain = has_conservative_unknown
            if (fault.fault_type == "withhold_response" and captured_rt is None
                    and not (old_timeout_entries and new_timeout_entries)
                    and any(key[3] == "SEND_REQ" for key in state_index)):
                uncertain = True
                diagnostics.append(dict(code="STATE_TIMEOUT_UNRESOLVED", logical=point.logical,
                                        attempt=point.attempt, stage="SEND_REQ", field_name="client.readTimeout",
                                        old_path_id=old_pid, new_path_id=new_pid,
                                        message="Expected one positive send timeout on each side"))
            solver.push()
            solver.add(*point_constraints)
            r0 = build_fault_relation_z3(
                env, fault, o_f_entries, old_timeout_entries, captured_read_timeout_ms=captured_rt
            )
            r1 = build_fault_relation_z3(
                env, fault, n_f_entries, new_timeout_entries, captured_read_timeout_ms=captured_rt
            )
            for c in r0 + r1:
                solver.add(c)

            check_res = solver.check()
            if check_res == z3.sat:
                model = solver.model()
                if not uncertain:
                    model = _refine_compact_withhold_model(
                        solver, fault, all_timeout_entries, captured_rt, model
                    )
                solver.pop()
                if uncertain:
                    if best_non_sat_status != "TIMEOUT":
                        best_non_sat_status = "UNKNOWN"
                        best_non_sat_point = point
                        best_non_sat_fault = fault
                    continue

                shared_inputs = {
                    raw_name: env.decode_model_value(model, entry)
                    for raw_name, entry in sorted(shared_input_entries.items())
                }
                fault_plan = materialize_fault_plan(fault, model)
                setup_hints = _extract_setup_hints(
                    shared_inputs, used_old_bindings, used_new_bindings, fault_plan
                )
                results.append(
                    {
                        "solver_status": "SAT",
                        "fault_category": fault_category_for(
                            fault.fault_type, fault.status_code
                        ),
                        "shared_inputs": shared_inputs,
                        "setup_hints": setup_hints,
                        "injection_point": point.to_contract_dict(),
                        "fault_plan": fault_plan,
                    }
                )
                found_sat = True
            elif check_res == z3.unknown:
                reason = solver.reason_unknown()
                solver.pop()
                status = "TIMEOUT" if "timeout" in str(reason).lower() else "UNKNOWN"
                if status == "TIMEOUT":
                    diagnostics.append(
                        {
                            "code": "SMT_TIMEOUT",
                            "message": f"Z3 timed out ({bounds['smt_timeout_ms']}ms) on ({old_pid}, {new_pid})",
                            "old_path_id": old_pid,
                            "new_path_id": new_pid,
                        }
                    )
                if best_non_sat_status != "TIMEOUT":
                    best_non_sat_status = status
                    best_non_sat_point = point
                    best_non_sat_fault = fault
            else:
                solver.pop()
                if best_non_sat_status is None:
                    best_non_sat_status = "UNSAT"
                    best_non_sat_point = point
                    best_non_sat_fault = fault

    if not found_sat:
        final_status = best_non_sat_status or "UNSAT"
        f_cat = (
            fault_category_for(best_non_sat_fault.fault_type, best_non_sat_fault.status_code)
            if best_non_sat_fault is not None
            else None
        )
        results.append(
            {
                "solver_status": final_status,
                "fault_category": f_cat,
                "shared_inputs": {},
                "setup_hints": [],
                "injection_point": best_non_sat_point.to_contract_dict()
                if best_non_sat_point
                else None,
                "fault_plan": None,
            }
        )

    return results


def _filter_fault_entries(
    entries: list[SymbolEntry],
    hook_symbol: str | None,
    prefix: str,
) -> list[SymbolEntry]:
    if not hook_symbol:
        return entries
    target = f"{prefix}{hook_symbol}"
    exact = [e for e in entries if e.name == target or e.name == hook_symbol]
    # Keep all side fault entries if the hook symbol is one of multiple correlated outcomes
    return exact if exact and len(entries) == 1 else entries


class _Path:
    """Keep raw IDs for output. Only content keys may be shared across anchors."""

    def __init__(self, path):
        self.raw = path
        self.effects = path.get("observed_effects") or []
        self.hooks = path.get("injection_hooks") or []
        self.effect_key = sha256_json(self.effects)
        self.hook_key = sha256_json(self.hooks)

    @cached_property
    def solve_key(self):
        # Includes symbols, constraints, feasibility, ordered hooks/effects and
        # trace provenance. Only compute this for paths that reach the solver.
        return sha256_json({k: v for k, v in self.raw.items() if k != "path_id"})


class _Pairing:
    """Share work only within a batch with one snapshot, fault catalog and budget."""

    def __init__(self, state_index, bounds, diagnostics, include_reserved_faults):
        self.state_index = state_index
        self.bounds = bounds
        self.diagnostics = diagnostics
        self.include_reserved = include_reserved_faults
        self.diffs = {}
        self.alignments = {}
        self.solutions = {}
        self.stats = Counter(path_pairs=0, effect_comparisons=0, same_effect_pairs=0,
                             single_side_infeasible_pairs=0, alignment_checks=0,
                             aligned_pairs=0, solver_runs=0, solver_cache_hits=0)

    @staticmethod
    def _remember(cache, key, value):
        # Bound auxiliary memory even when every pair has a different signature.
        if len(cache) >= 4096:
            cache.clear()
        cache[key] = value

    def _solve(self, old, new, points):
        self.stats["aligned_pairs"] += 1
        key = (old.solve_key, new.solve_key)
        if key in self.solutions:
            self.stats["solver_cache_hits"] += 1
            return deepcopy(self.solutions[key])
        self.stats["solver_runs"] += 1
        before = len(self.diagnostics)
        results = _solve_aligned_pair(
            old.raw, new.raw, points, self.state_index, self.bounds, self.diagnostics,
            include_reserved_faults=self.include_reserved,
        )
        # Diagnostics can name particular paths. Never replay a timeout, an
        # incomplete result or another path's diagnostic from a cache.
        if len(self.diagnostics) == before and all(
            g["solver_status"] in ("SAT", "UNSAT") for g in results
        ):
            self._remember(self.solutions, key, deepcopy(results))
        return results

    def evaluate(self, old: _Path, new: _Path, goal_counter: list[int]):
        self.stats["path_pairs"] += 1
        key = (old.effect_key, new.effect_key)
        if key not in self.diffs:
            self.stats["effect_comparisons"] += 1
            self._remember(self.diffs, key, compare_observed_effects(old.effects, new.effects))
        diff = self.diffs[key]
        if diff is None:
            self.stats["same_effect_pairs"] += 1
            return []

        old_pid = str(old.raw.get("path_id", "old_unknown"))
        new_pid = str(new.raw.get("path_id", "new_unknown"))
        if old.raw.get("feasibility") == "INFEASIBLE" or new.raw.get("feasibility") == "INFEASIBLE":
            self.stats["single_side_infeasible_pairs"] += 1
            results = [dict(solver_status="UNSAT", fault_category=None, shared_inputs={},
                            setup_hints=[], injection_point=None, fault_plan=None)]
        else:
            key = (old.hook_key, new.hook_key)
            if key not in self.alignments:
                self.stats["alignment_checks"] += 1
                self._remember(self.alignments, key, classify_injection_points(
                    old.hooks, new.hooks, max_sends=self.bounds["max_sends"],
                ))
            points, reason = self.alignments[key]
            if points:
                results = self._solve(old, new, points)
            else:
                self.diagnostics.append(dict(
                    code="NO_CORRESPONDENCE", reason=reason, old_path_id=old_pid, new_path_id=new_pid,
                    message=f"No common injection point for {old_pid} and {new_pid} ({reason})",
                ))
                results = [dict(solver_status="NOT_SOLVED", no_correspondence=True,
                                no_correspondence_reason=reason, fault_category=None,
                                shared_inputs={}, setup_hints=[], injection_point=None, fault_plan=None)]

        for row in results:
            goal_counter[0] += 1
            row.update(goal_id=f"G{goal_counter[0]:04d}", old_path_id=old_pid, new_path_id=new_pid,
                       generation_source="JOINT_SMT", observed_difference=deepcopy(diff),
                       cutoffs=list(old.raw.get("cutoffs") or []) + list(new.raw.get("cutoffs") or []))
        return results


def generate_fallback_enum_goals(
    stage_candidates: list[dict[str, Any]],
    *,
    old_path_id: str | None,
    new_path_id: str | None,
    reason: str,
    goal_counter: list[int],
    max_goals: int = 6,
    global_seen: set[tuple[str, int, str, str, int | None]] | None = None,
) -> list[dict[str, Any]]:
    """Controlled slice-level fallback fault enumeration (explicitly marked FALLBACK_ENUM)."""
    goals: list[dict[str, Any]] = []
    seen = global_seen if global_seen is not None else set()

    for sc in stage_candidates:
        if (
            sc.get("rejected")
            or sc.get("status") in ("REJECTED", "NO_CORRESPONDENCE")
        ):
            continue
        raw_stage = sc.get("stage")
        if not raw_stage or not isinstance(raw_stage, str):
            continue
        stage = raw_stage.strip().upper()
        if not stage or stage == "NONE":
            continue
        logical = str(sc.get("logical") or "L1")
        attempt = int(sc.get("attempt") or 1)
        explicit_bounds = sc.get("boundary_candidates")
        if isinstance(explicit_bounds, list) and explicit_bounds:
            boundaries = [str(b) for b in explicit_bounds]
        else:
            boundaries = list(STAGE_DEFAULT_BOUNDARIES.get(stage, ()))
        if not boundaries:
            continue
        for boundary in boundaries:
            for fault in candidate_faults_for_boundary(str(boundary), include_reserved=False):
                key = (logical, attempt, str(boundary), fault.fault_type, fault.status_code)
                if key in seen:
                    continue
                seen.add(key)
                goal_counter[0] += 1
                plan = materialize_fault_plan(fault, model=None)
                goals.append(
                    {
                        "goal_id": f"G{goal_counter[0]:04d}",
                        "old_path_id": old_path_id,
                        "new_path_id": new_path_id,
                        "observed_difference": {
                            "category": "FALLBACK_SLICE_PROBE",
                            "target": "observable_behavior",
                            "unit": "unpredicted_probe",
                            "old_value": None,
                            "new_value": None,
                            "description": f"Slice-level fallback enumeration ({reason}) at stage={stage}",
                        },
                        "solver_status": "NOT_SOLVED",
                        "generation_source": "FALLBACK_ENUM",
                        "fault_category": fault_category_for(
                            fault.fault_type, fault.status_code
                        ),
                        "shared_inputs": {},
                        "setup_hints": _extract_setup_hints({}, [], [], plan),
                        "injection_point": {
                            "logical": logical,
                            "attempt": attempt,
                            "boundary": str(boundary),
                        },
                        "fault_plan": plan,
                        "cutoffs": [reason],
                    }
                )
                if len(goals) >= max_goals:
                    return goals
    return goals


def compute_summary(goals: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute M2-CONTRACT.md §3 summary statistics with 407 vs NETWORK_FAULT separation."""
    by_status = {"SAT": 0, "UNSAT": 0, "UNKNOWN": 0, "TIMEOUT": 0, "NOT_SOLVED": 0}
    by_source = {"JOINT_SMT": 0, "FALLBACK_ENUM": 0}
    by_category: dict[str, dict[str, int]] = {
        "PROTOCOL_CHALLENGE": {"total": 0, "sat": 0, "fallback_enum": 0},
        "NETWORK_FAULT": {"total": 0, "sat": 0, "fallback_enum": 0},
    }

    sat_executed = 0
    sat_exec_failed = 0
    no_correspondence_reasons = Counter(dict.fromkeys(NO_CORRESPONDENCE_REASONS, 0))
    failure_attributions: dict[str, int] = {}
    failure_attribution_goal_ids: dict[str, list[str]] = {}
    executed_goal_ids: list[str] = []

    for g in goals:
        if g.get("no_correspondence"):
            no_correspondence_reasons[g.get("no_correspondence_reason") or "UNSPECIFIED"] += 1
        st = g.get("solver_status", "UNKNOWN")
        if st in by_status:
            by_status[st] += 1
        src = g.get("generation_source", "JOINT_SMT")
        if src in by_source:
            by_source[src] += 1
        cat = g.get("fault_category")
        if cat in by_category:
            by_category[cat]["total"] += 1
            if st == "SAT":
                by_category[cat]["sat"] += 1
            if src == "FALLBACK_ENUM":
                by_category[cat]["fallback_enum"] += 1

        verif = g.get("verification")
        if isinstance(verif, dict) and verif.get("executed"):
            gid = str(g.get("goal_id") or "")
            if gid:
                executed_goal_ids.append(gid)
            if st == "SAT":
                sat_executed += 1
                if not (verif.get("injection_activated") and verif.get("observed_diff_matched")):
                    sat_exec_failed += 1
            reason = verif.get("failure_reason")
            if reason:
                failure_attributions[reason] = failure_attributions.get(reason, 0) + 1
                if gid:
                    failure_attribution_goal_ids.setdefault(reason, []).append(gid)

    sat_unexecuted = max(0, by_status["SAT"] - sat_executed)
    sat_failed_rate = (
        round(sat_exec_failed / sat_executed, 4) if sat_executed > 0 else None
    )

    return {
        "total_goal_pairs": len(goals),
        "sat_count": by_status["SAT"],
        "unsat_count": by_status["UNSAT"],
        "unknown_count": by_status["UNKNOWN"],
        "timeout_count": by_status["TIMEOUT"],
        "not_solved_count": by_status["NOT_SOLVED"],
        "no_correspondence_count": sum(no_correspondence_reasons.values()),
        "no_correspondence_by_reason": dict(no_correspondence_reasons),
        "joint_smt_count": by_source["JOINT_SMT"],
        "fallback_enum_count": by_source["FALLBACK_ENUM"],
        "by_fault_category": by_category,
        "sat_executed_count": sat_executed,
        "sat_unexecuted_count": sat_unexecuted,
        "sat_execution_failed_count": sat_exec_failed,
        "sat_execution_failed_rate": sat_failed_rate,
        "executed_goal_ids": executed_goal_ids,
        "failure_attribution_counts": failure_attributions,
        "failure_attribution_goal_ids": failure_attribution_goal_ids,
    }


def solve_path_summaries(
    path_summaries: dict[str, Any],
    runtime_states: dict[str, Any] | None = None,
    *,
    bounds_override: dict[str, Any] | None = None,
    enable_fallback_enum: bool = True,
    include_reserved_faults: bool = False,
) -> dict[str, Any]:
    """Main joint-solving pipeline: path_summaries + runtime_states -> test_goals.json."""
    bounds = normalize_bounds(path_summaries.get("bounds"))
    if bounds_override:
        bounds = normalize_bounds({**bounds, **bounds_override})

    state_index = _index_runtime_states(runtime_states)
    diagnostics: list[dict[str, Any]] = []
    goals: list[dict[str, Any]] = []
    goal_counter = [0]

    # Propagate upstream diagnostics from path_summaries and runtime_states
    for d in path_summaries.get("diagnostics") or []:
        diagnostics.append({"upstream": "path_summaries", **d})
    if runtime_states:
        for d in runtime_states.get("diagnostics") or []:
            diagnostics.append({"upstream": "runtime_states", **d})

    sides = path_summaries.get("sides") or {}
    old_anchors = list((sides.get("old") or {}).get("anchors") or [])
    new_anchors = list((sides.get("new") or {}).get("anchors") or [])

    anchor_pairs, unmatched_anchors = _pair_anchors(old_anchors, new_anchors)
    pairing = _Pairing(state_index, bounds, diagnostics, include_reserved_faults)
    # The same anchor object may participate in many matches. Its external
    # anchor_id is not a unique dictionary key across versions.
    prepared = {
        id(a): [_Path(p) for p in (a.get("paths") or [])[:bounds["max_paths_per_anchor"]]]
        for a in old_anchors + new_anchors
    }
    fallback_seen: set[tuple[str, int, str, str, int | None]] = set()

    for old_anchor, new_anchor in anchor_pairs:
        old_paths, new_paths = prepared[id(old_anchor)], prepared[id(new_anchor)]
        if not enable_fallback_enum and (not old_paths or not new_paths):
            continue
        pair_goals_before = len(goals)

        for op in old_paths:
            for np in new_paths:
                goals.extend(pairing.evaluate(op, np, goal_counter))

        # Check if we need controlled slice-level fallback enumeration
        if not enable_fallback_enum:
            continue
        pair_goals_slice = goals[pair_goals_before:]
        has_sat = any(g.get("solver_status") == "SAT" for g in pair_goals_slice)
        statuses = {
            str(old_anchor.get("exploration_status", "")),
            str(new_anchor.get("exploration_status", "")),
        }
        if not has_sat and (statuses & {"UNSUPPORTED", "FAILED", "PARTIAL_BOUNDED"}):
            stage_cands = list(old_anchor.get("stage_candidates") or []) + list(
                new_anchor.get("stage_candidates") or []
            )
            fb_goals = generate_fallback_enum_goals(
                stage_cands,
                old_path_id=old_paths[0].raw.get("path_id") if old_paths else None,
                new_path_id=new_paths[0].raw.get("path_id") if new_paths else None,
                reason=f"ANCHOR_STATUS:{','.join(sorted(statuses))}",
                goal_counter=goal_counter,
                global_seen=fallback_seen,
            )
            goals.extend(fb_goals)

    # Handle unmatched single-side anchors (added/deleted in one version)
    for side_label, anchor in unmatched_anchors:
        paths = list(anchor.get("paths") or [])
        pid = paths[0].get("path_id") if paths else None
        diagnostics.append(
            {
                "code": "SINGLE_SIDE_ANCHOR",
                "message": (
                    f"Anchor {anchor.get('anchor_id')} exists only on side {side_label}; "
                    "emitted single-side fallback/record."
                ),
                "side": side_label,
                "anchor_id": anchor.get("anchor_id"),
            }
        )
        if enable_fallback_enum and anchor.get("stage_candidates"):
            fb_goals = generate_fallback_enum_goals(
                list(anchor.get("stage_candidates") or []),
                old_path_id=pid if side_label == "OLD" else None,
                new_path_id=pid if side_label == "NEW" else None,
                reason=f"SINGLE_SIDE_{side_label}",
                goal_counter=goal_counter,
                max_goals=3,
                global_seen=fallback_seen,
            )
            goals.extend(fb_goals)

    return {
        "schema_version": SCHEMA_VERSION,
        "old_version": path_summaries.get("old_version", {}),
        "new_version": path_summaries.get("new_version", {}),
        "path_summaries_sha256": sha256_json(path_summaries),
        "pairing": {"anchor_pairs": len(anchor_pairs), **pairing.stats},
        "runtime_states_sha256": sha256_json(runtime_states) if runtime_states else None,
        "bounds": bounds,
        "goals": goals,
        "summary": compute_summary(goals),
        "diagnostics": diagnostics,
    }


def fallback_from_m1_analysis(
    program_analysis: dict[str, Any],
    runtime_states: dict[str, Any] | None = None,
    *,
    bounds_override: dict[str, Any] | None = None,
    max_goals_per_stage: int = 3,
) -> dict[str, Any]:
    """Slice-level controlled fallback enumeration directly from M1 program_analysis.json.

    Used only when B's path_summaries.json is unavailable; every generated goal is explicitly
    labeled generation_source='FALLBACK_ENUM' and solver_status='NOT_SOLVED'.
    Honors M1 boundaries: rejects unverified heuristic RETRY candidates and propagates
    DEPTH_CUTOFF_SUMMARY / CALL_TARGET_INCOMPLETE diagnostics.
    """
    bounds = normalize_bounds(bounds_override)
    diagnostics: list[dict[str, Any]] = [
        {
            "code": "FALLBACK_FROM_M1_ONLY",
            "message": (
                "path_summaries.json not provided; generated controlled slice-level "
                "FALLBACK_ENUM goals from M1 stage_candidates."
            ),
        }
    ]
    goals: list[dict[str, Any]] = []
    goal_counter = [0]

    # Propagate M1 incomplete/cutoff diagnostics
    for d in program_analysis.get("diagnostics") or []:
        code = str(d.get("code", ""))
        if code in (
            "DEPTH_CUTOFF_SUMMARY",
            "CALL_TARGET_INCOMPLETE",
            "HEAP_SCOPE_LIMIT",
            "DEPTH_LIMIT",
        ):
            diagnostics.append({"upstream": "m1_program_analysis", **d})

    # Extract stage candidates from M1 stage_candidates (respecting RETRY verification boundary)
    raw_candidates = program_analysis.get("stage_candidates") or []
    verified_candidates: list[dict[str, Any]] = []
    seen_stages: set[str] = set()

    if isinstance(raw_candidates, dict):
        items = []
        for side_list in raw_candidates.values():
            if isinstance(side_list, list):
                items.extend(side_list)
        raw_candidates = items

    for cand in raw_candidates:
        if not isinstance(cand, dict):
            continue
        stage = str(cand.get("stage") or cand.get("canonical_stage") or "").upper()
        if not stage:
            continue
        source = str(cand.get("source") or cand.get("match_source") or "")
        # M2-PLAN rule: reject unverified heuristic RETRY candidates
        if stage == "RETRY" and "HEURISTIC" in source.upper():
            diagnostics.append(
                {
                    "code": "RETRY_CANDIDATE_REJECTED",
                    "message": f"Rejected unverified heuristic RETRY candidate: {cand.get('method') or cand}",
                }
            )
            continue
        if stage in STAGE_DEFAULT_BOUNDARIES and stage not in seen_stages:
            seen_stages.add(stage)
            verified_candidates.append(
                {
                    "stage": stage,
                    "logical": "L1",
                    "attempt": 1,
                    "boundary_candidates": list(STAGE_DEFAULT_BOUNDARIES[stage]),
                }
            )

    if not verified_candidates:
        # Derive from M1 stage_comparison if stage_candidates list is empty/structured differently
        sc_comp = program_analysis.get("stage_comparison") or {}
        for stage in ("SEND_REQ", "READ_RESP", "RECOVER", "FOLLOWUP", "CONNECT"):
            if stage in str(sc_comp):
                verified_candidates.append(
                    {
                        "stage": stage,
                        "logical": "L1",
                        "attempt": 1,
                        "boundary_candidates": list(STAGE_DEFAULT_BOUNDARIES[stage]),
                    }
                )

    fallback_seen: set[tuple[str, int, str, str, int | None]] = set()
    for vc in verified_candidates:
        goals.extend(
            generate_fallback_enum_goals(
                [vc],
                old_path_id=None,
                new_path_id=None,
                reason="M1_SLICE_FALLBACK_NO_PATH_SUMMARIES",
                goal_counter=goal_counter,
                max_goals=max_goals_per_stage,
                global_seen=fallback_seen,
            )
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "old_version": program_analysis.get("old_version", {}),
        "new_version": program_analysis.get("new_version", {}),
        "path_summaries_sha256": None,
        "runtime_states_sha256": sha256_json(runtime_states) if runtime_states else None,
        "bounds": bounds,
        "goals": goals,
        "summary": compute_summary(goals),
        "diagnostics": diagnostics,
    }
