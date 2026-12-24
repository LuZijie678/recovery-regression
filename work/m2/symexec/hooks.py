"""B-side admissibility checks. A static retry candidate never creates a hook."""

# Stage/boundary pairs shared with solver.fault_model (checked in tests).
BOUNDARIES = {
    "CONNECT": {"during_connect"},
    "NEW_STREAM": {"during_connect"},
    "SEND_REQ": {"request_received", "after_request_body_read"},
    "READ_RESP": {"after_request_body_read", "during_response_body", "request_received"},
    "RECOVER": {"after_request_body_read", "during_connect", "during_response_body"},
    "RECOVER_EXCEPTION": {"after_request_body_read", "during_connect"},
    "FOLLOWUP": {"request_received", "after_request_body_read"},
}
OUTCOMES = {
    "status": {"request_received", "after_request_body_read"},
    "exception": {"during_connect", "after_request_body_read", "during_response_body"},
}


def hook_error(hook, kind, maximum, *, context=None, last_send=None):
    if not isinstance(hook, dict) or kind not in OUTCOMES:
        return "missing hook or unsupported outcome"
    logical, attempt = hook.get("logical"), hook.get("attempt")
    if not isinstance(logical, str) or not logical.strip():
        return "logical"
    if type(attempt) is not int or not 1 <= attempt <= maximum:
        return "attempt"
    if context and context.get("logical") != logical:
        return "context.logical"
    if last_send:
        if last_send.get("logical") != logical or last_send["attempt"] != attempt:
            return "send coordinate"
    elif context and context.get("attempt") != attempt:
        return "context.attempt"
    stage, bounds = hook.get("stage"), hook.get("boundary_candidates")
    if not isinstance(stage, str) or stage not in BOUNDARIES:
        return "stage"
    allowed = BOUNDARIES[stage] & OUTCOMES[kind]
    if not isinstance(bounds, list) or not bounds or not all(
            isinstance(b, str) and b in allowed for b in bounds):
        return "boundary_candidates"
    return None


def retry_trace(events, logical, attempt):
    """Look for adjacent sends around a positive recovery in one Agent run."""
    if not isinstance(logical, str) or not logical.strip() or type(attempt) is not int or attempt < 1:
        return False
    if not isinstance(events, list) or not events or not all(isinstance(e, dict) for e in events):
        return False
    run = events[0].get("run")
    if not run or any(e.get("src") != "agent" or e.get("run") != run for e in events):
        return False
    trace = [e for e in events if e.get("logical") == logical]
    if any(type(e.get("attempt")) is not int for e in trace):
        return False
    sends = [i for i, e in enumerate(trace) if e.get("ev") == "SEND_REQ"]
    for start, end in zip(sends, sends[1:]):
        if trace[start]["attempt"] != attempt or trace[end]["attempt"] != attempt + 1:
            continue
        exception = False
        for e in trace[start+1:end]:
            if e["attempt"] != attempt:
                continue
            if e.get("ev") == "RECOVER_EXCEPTION" and e.get("detail"):
                exception = True
            if exception and e.get("ev") == "RECOVER_RESULT" and e.get("detail") == "non-null":
                return True
    return False


def proven_retry(evidence, anchor, version):
    if (not isinstance(evidence, dict) or evidence.get("guard_passed") is not True
            or type(evidence.get("guard")) is not int
            or evidence.get("guard") not in anchor.get("guards", [])
            or not version.get("jar_sha256") or evidence.get("jar_sha256") != version["jar_sha256"]):
        return False
    return retry_trace(evidence.get("agent_events"), evidence.get("logical"), evidence.get("attempt"))


def check_repeated_send(path, evidence, anchor, version):
    """Keep raw sends. A follow-up or loop alone is not proof of a retry."""
    if path["injection_hooks"]:
        return None
    sends = [e for e in path["observed_effects"] if e["kind"] == "SEND_REQUEST"]
    if not sends or (len(sends) == 1 and sends[0]["attempt"] == 1):
        return None
    if not proven_retry(evidence, anchor, version):
        return "MISSING_GUARD_OR_TRACE"
    if evidence["guard"] not in path["jimple_nodes"]:
        return "GUARD_NOT_ON_PATH"
    if not any(first.get("logical") == second.get("logical") == evidence["logical"]
               and first["attempt"] == evidence["attempt"] and second["attempt"] == first["attempt"] + 1
               for first, second in zip(sends, sends[1:])):
        return "SEND_COORDINATE_MISMATCH"
    return "TRACE_CONFIRMED"
