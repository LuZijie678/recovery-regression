"""Fault models R_i(s_i, F, z_i), SameInjectionPoint alignment, and FaultPlan rendering.

Implements docs/m2/M2-CONTRACT.md §3-§4 and docs/ALGORITHM-IMPLEMENTATION-v4.md §5.5.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import z3

from .expr_z3 import SymbolEntry, Z3ContextEnv

# MVP fault catalog aligned with M2-CONTRACT.md §4.
FAULT_SPECS: dict[str, dict[str, Any]] = {
    "close_connection": {
        "boundaries": ("during_connect", "after_request_body_read", "during_response_body"),
        "exceptions": (
            "java.io.IOException",
            "java.io.EOFException",
            "java.net.SocketException",
        ),
        "connect_exceptions": (
            "java.net.ConnectException",
            "java.net.SocketException",
            "java.io.IOException",
        ),
        "produces_status": False,
        "reserved": False,
    },
    "withhold_response": {
        "boundaries": ("after_request_body_read",),
        "exceptions": ("java.net.SocketTimeoutException",),
        "produces_status": False,
        "reserved": False,
    },
    "reply_status": {
        "boundaries": ("request_received", "after_request_body_read"),
        "supported_statuses": (407, 408, 503),
        "exceptions": (),
        "produces_status": True,
        "reserved": False,
    },
    "truncate_response": {
        "boundaries": ("during_response_body",),
        "exceptions": (
            "java.io.EOFException",
            "java.net.ProtocolException",
            "java.io.IOException",
        ),
        "produces_status": False,
        "reserved": True,
    },
}

# Canonical stage -> default allowed boundaries when a hook omits explicit boundary_candidates.
STAGE_DEFAULT_BOUNDARIES: dict[str, tuple[str, ...]] = {
    "CONNECT": ("during_connect",),
    "NEW_STREAM": ("during_connect",),
    "SEND_REQ": ("request_received", "after_request_body_read"),
    "READ_RESP": ("after_request_body_read", "during_response_body", "request_received"),
    "RECOVER": ("after_request_body_read", "during_connect", "during_response_body"),
    "RECOVER_EXCEPTION": ("after_request_body_read", "during_connect"),
    "FOLLOWUP": ("request_received", "after_request_body_read"),
}


def fault_category_for(fault_type: str, status: int | None = None) -> str:
    """Classify 407 as PROTOCOL_CHALLENGE and all other MVP faults as NETWORK_FAULT."""
    if fault_type == "reply_status" and status == 407:
        return "PROTOCOL_CHALLENGE"
    return "NETWORK_FAULT"


@dataclass(frozen=True)
class AlignedInjectionPoint:
    logical: str
    attempt: int
    stage: str
    boundary: str
    old_fault_symbol: str | None = None
    new_fault_symbol: str | None = None

    def to_contract_dict(self) -> dict[str, Any]:
        return {
            "logical": self.logical,
            "attempt": self.attempt,
            "boundary": self.boundary,
        }


def _hook_boundaries(hook: dict[str, Any]) -> tuple[str, ...]:
    if "boundary_candidates" not in hook:
        return STAGE_DEFAULT_BOUNDARIES.get(str(hook.get("stage")), ())
    bounds = hook["boundary_candidates"]
    if not isinstance(bounds, list):
        return ()
    return tuple(b for b in bounds if isinstance(b, str) and b.strip())


def classify_injection_points(
    old_hooks: list[dict[str, Any]],
    new_hooks: list[dict[str, Any]],
    *,
    max_sends: int = 3,
    default_logical: str = "L1",
) -> tuple[list[AlignedInjectionPoint], str | None]:
    """Return all shared points or the deepest matching step reached by any hook pair."""
    if not old_hooks and not new_hooks:
        return [], "BOTH_NO_HOOK"
    if not old_hooks or not new_hooks:
        return [], "OLD_NO_HOOK" if not old_hooks else "NEW_NO_HOOK"

    def eligible(hooks):
        valid = []
        reason = "INVALID_COORDINATE"
        for hook in hooks:
            if not isinstance(hook, dict):
                continue
            logical, attempt = hook.get("logical", default_logical), hook.get("attempt", 1)
            if not isinstance(logical, str) or not logical.strip() or type(attempt) is not int:
                continue
            if not 1 <= attempt <= max_sends:
                reason = "ATTEMPT_OUT_OF_BOUNDS"
                continue
            valid.append((logical, attempt, _hook_boundaries(hook), hook))
        return valid, reason

    old, old_reason = eligible(old_hooks)
    new, new_reason = eligible(new_hooks)
    if not old or not new:
        return [], old_reason if not old else new_reason

    aligned = []
    seen = set()
    same_logical = same_attempt = have_boundaries = False
    for logical, attempt, old_bounds, oh in old:
        for new_logical, new_attempt, new_bounds, nh in new:
            if logical != new_logical:
                continue
            same_logical = True
            if attempt != new_attempt:
                continue
            same_attempt = True
            if not old_bounds or not new_bounds:
                continue
            have_boundaries = True
            old_stage = str(oh.get("stage") or "READ_RESP")
            stage = old_stage if old_stage == nh.get("stage") else f"{old_stage}/{nh.get('stage')}"
            old_sym, new_sym = oh.get("fault_outcome_symbol"), nh.get("fault_outcome_symbol")
            for boundary in old_bounds:
                key = (logical, attempt, boundary, old_sym, new_sym)
                if boundary not in new_bounds or key in seen:
                    continue
                seen.add(key)
                aligned.append(AlignedInjectionPoint(
                    logical, attempt, stage, boundary,
                    str(old_sym) if old_sym else None, str(new_sym) if new_sym else None,
                ))
    if aligned:
        return aligned, None
    if not same_logical:
        return [], "LOGICAL_MISMATCH"
    if not same_attempt:
        return [], "ATTEMPT_MISMATCH"
    return [], "BOUNDARY_MISMATCH" if have_boundaries else "NO_BOUNDARY"


def align_injection_points(
    old_hooks: list[dict[str, Any]],
    new_hooks: list[dict[str, Any]],
    *,
    max_sends: int = 3,
    default_logical: str = "L1",
) -> list[AlignedInjectionPoint]:
    """List shared (logical, attempt, boundary) points in original hook order."""
    return classify_injection_points(
        old_hooks, new_hooks, max_sends=max_sends, default_logical=default_logical,
    )[0]


@dataclass
class FaultCandidateVars:
    """Symbolic parameters of a physical fault action F."""

    fault_type: str
    boundary: str
    status_code: int | None = None
    delay_ms_var: z3.BitVecRef | None = None
    bytes_before_cut_var: z3.BitVecRef | None = None
    max_activations: int = 1
    headers: dict[str, str] = field(default_factory=dict)
    subsequent_response: int = 200


def candidate_faults_for_boundary(
    boundary: str,
    *,
    include_reserved: bool = False,
) -> list[FaultCandidateVars]:
    """Enumerate valid physical fault configurations F permitted at a given boundary."""
    cands: list[FaultCandidateVars] = []
    for ftype, spec in FAULT_SPECS.items():
        if spec["reserved"] and not include_reserved:
            continue
        if boundary not in spec["boundaries"]:
            continue
        if ftype == "reply_status":
            for code in spec["supported_statuses"]:
                headers = (
                    {"Proxy-Authenticate": 'Basic realm="harness"'} if code == 407 else {}
                )
                cands.append(
                    FaultCandidateVars(
                        fault_type="reply_status",
                        boundary=boundary,
                        status_code=code,
                        headers=headers,
                        subsequent_response=200,
                    )
                )
        elif ftype == "withhold_response":
            cands.append(
                FaultCandidateVars(
                    fault_type="withhold_response",
                    boundary=boundary,
                    delay_ms_var=z3.BitVec("F__withhold_delay_ms", 32),
                    subsequent_response=200,
                )
            )
        elif ftype == "close_connection":
            cands.append(
                FaultCandidateVars(
                    fault_type="close_connection",
                    boundary=boundary,
                    subsequent_response=200,
                )
            )
        elif ftype == "truncate_response":
            cands.append(
                FaultCandidateVars(
                    fault_type="truncate_response",
                    boundary=boundary,
                    bytes_before_cut_var=z3.BitVec("F__truncate_bytes", 32),
                    subsequent_response=200,
                )
            )
    return cands


def _looks_like_status_symbol(entry: SymbolEntry) -> bool:
    low = (entry.name + " " + entry.origin).lower()
    return entry.sort in ("BV32", "BV64") and any(
        tok in low for tok in ("status", "http_code", "response_code", "code")
    )


def _looks_like_proxy_auth_header(entry: SymbolEntry) -> bool:
    low = (entry.name + " " + entry.origin).lower()
    return entry.sort == "BOOL" and "proxy_auth" in low


def _looks_like_read_timeout(entry: SymbolEntry) -> bool:
    low = (entry.name + " " + entry.origin).lower()
    return entry.sort in ("BV32", "BV64") and "read_timeout" in low or "readtimeout" in low


def build_fault_relation_z3(
    env: Z3ContextEnv,
    fault: FaultCandidateVars,
    side_fault_entries: list[SymbolEntry],
    side_timeout_entries: list[SymbolEntry],
    *,
    captured_read_timeout_ms: int | None = None,
) -> list[z3.BoolRef]:
    """Encode R_i(s_i, F, z_i) relating physical fault F to side-i fault outcome symbols z_i."""
    constraints: list[z3.BoolRef] = []
    spec = FAULT_SPECS[fault.fault_type]

    if fault.fault_type == "withhold_response":
        assert fault.delay_ms_var is not None
        delay = fault.delay_ms_var
        min_delay = 500
        max_delay = 10000
        if captured_read_timeout_ms is not None and captured_read_timeout_ms > 0:
            min_delay = max(min_delay, captured_read_timeout_ms + 750)
            max_delay = max(max_delay, min_delay + 2000)
        constraints.append(delay >= z3.BitVecVal(min_delay, 32))
        constraints.append(delay <= z3.BitVecVal(max_delay, 32))
        # Physical timing requirement: delay_ms > read_timeout_ms (+ safety margin).
        for t_entry in side_timeout_entries:
            t_var = t_entry.z3_var
            if z3.is_bv(t_var) and t_var.size() == 64:
                delay_ext = z3.SignExt(32, delay)
                constraints.append(t_var > z3.BitVecVal(0, 64))
                constraints.append(t_var <= z3.BitVecVal(5000, 64))
                constraints.append(delay_ext >= t_var + z3.BitVecVal(500, 64))
            elif z3.is_bv(t_var) and t_var.size() == 32:
                constraints.append(t_var > z3.BitVecVal(0, 32))
                constraints.append(t_var <= z3.BitVecVal(5000, 32))
                constraints.append(delay >= t_var + z3.BitVecVal(500, 32))

    elif fault.fault_type == "truncate_response":
        assert fault.bytes_before_cut_var is not None
        constraints.append(fault.bytes_before_cut_var >= z3.BitVecVal(16, 32))
        constraints.append(fault.bytes_before_cut_var <= z3.BitVecVal(256, 32))

    allowed_exceptions: tuple[str, ...] = spec["exceptions"]
    if fault.fault_type == "close_connection" and fault.boundary == "during_connect":
        allowed_exceptions = spec["connect_exceptions"]
    ex_type_ids = [env.types.register(ex_name) for ex_name in allowed_exceptions]

    for entry in side_fault_entries:
        if entry.sort == "REF_NULLABLE":
            if spec["produces_status"]:
                # reply_status does not throw an I/O exception
                constraints.append(entry.z3_var == z3.BitVecVal(0, 32))
            else:
                constraints.append(entry.z3_var != z3.BitVecVal(0, 32))
                if entry.type_var is not None and ex_type_ids:
                    constraints.append(
                        z3.Or(*[entry.type_var == z3.IntVal(tid) for tid in ex_type_ids])
                    )
        elif entry.sort == "TYPE":
            if spec["produces_status"]:
                constraints.append(entry.z3_var == z3.IntVal(0))
            elif ex_type_ids:
                constraints.append(
                    z3.Or(*[entry.z3_var == z3.IntVal(tid) for tid in ex_type_ids])
                )
        elif _looks_like_status_symbol(entry):
            width = entry.z3_var.size()
            if spec["produces_status"] and fault.status_code is not None:
                constraints.append(entry.z3_var == z3.BitVecVal(fault.status_code, width))
            else:
                # Non-status fault cannot produce an HTTP status code
                constraints.append(entry.z3_var == z3.BitVecVal(0, width))
        elif _looks_like_proxy_auth_header(entry):
            constraints.append(
                entry.z3_var == z3.BoolVal(fault.fault_type == "reply_status" and fault.status_code == 407)
            )
        elif entry.sort == "BOOL":
            # Generic boolean fault indicator (e.g. z_io_failed)
            low = (entry.name + " " + entry.origin).lower()
            if any(k in low for k in ("timeout", "timed_out")):
                constraints.append(entry.z3_var == z3.BoolVal(fault.fault_type == "withhold_response"))
            elif any(k in low for k in ("io_fail", "exception", "closed", "eof")):
                constraints.append(entry.z3_var == z3.BoolVal(not spec["produces_status"]))

    return constraints


def materialize_fault_plan(
    fault: FaultCandidateVars,
    model: z3.ModelRef | None = None,
) -> dict[str, Any]:
    """Convert a solved FaultCandidateVars + Z3 model into a contract fault_plan dict."""
    plan: dict[str, Any] = {
        "fault_type": fault.fault_type,
        "max_activations": fault.max_activations,
        "subsequent_response": fault.subsequent_response,
    }
    if fault.fault_type == "reply_status":
        plan["status"] = fault.status_code
        plan["headers"] = dict(fault.headers)
    elif fault.fault_type == "withhold_response":
        delay_ms = 3000
        if model is not None and fault.delay_ms_var is not None:
            delay_ms = int(model.evaluate(fault.delay_ms_var, model_completion=True).as_signed_long())
        plan["delay_ms"] = delay_ms
    elif fault.fault_type == "truncate_response":
        cut = 32
        if model is not None and fault.bytes_before_cut_var is not None:
            cut = int(
                model.evaluate(fault.bytes_before_cut_var, model_completion=True).as_signed_long()
            )
        plan["bytes_before_cut"] = cut
    return plan


def fault_plan_to_server_text(
    fault_plan: dict[str, Any],
    injection_point: dict[str, Any],
    *,
    include_seed_l0: bool = False,
) -> str:
    """Render a contract fault_plan + injection_point into FixedHttpServer FaultPlan text."""
    logical = str(injection_point.get("logical") or "L1")
    attempt = int(injection_point.get("attempt") or 1)
    ftype = fault_plan.get("fault_type")
    subsequent = int(fault_plan.get("subsequent_response", 200))

    lines: list[str] = []
    if include_seed_l0:
        lines.append('L0 1 normal 200 "seed connection pool"')

    if ftype == "withhold_response":
        delay_ms = int(fault_plan.get("delay_ms", 3000))
        lines.append(f"{logical} {attempt} withhold {delay_ms}")
    elif ftype == "close_connection":
        lines.append(f"{logical} {attempt} close")
    elif ftype == "reply_status":
        status = int(fault_plan.get("status", 408))
        lines.append(f'{logical} {attempt} status {status} "fault-{status}"')
    elif ftype == "truncate_response":
        cut = int(fault_plan.get("bytes_before_cut", 32))
        lines.append(f"{logical} {attempt} truncate {cut}")
    else:
        lines.append(f'{logical} {attempt} normal 200 "unsupported-fault"')

    lines.append(f'{logical} {attempt + 1} normal {subsequent} "subsequent"')
    lines.append(f'* * normal {subsequent} "ok"')
    return "\n".join(lines) + "\n"
