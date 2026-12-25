"""Controlled Harness replay verifier for M2 test_goals.json.

Executes generated FaultPlans against OLD and NEW OkHttp versions using FixedHttpServer
and StageAgent, checks injection activation and observable behavioral difference, and
backfills goal.verification + summary sat_execution_failed_count / sat_execution_failed_rate.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .contracts import sha256_json, valid_request_coordinate, validate_observed_difference
from .fault_model import fault_plan_to_server_text
from .joint_solver import compute_summary
from .state_capture import (
    CASE_CLASSES,
    HARNESS_DIR,
    JVM_OPENS,
    LIB_DIR,
    VERSION_CONFIGS,
    _jdk_java,
    _read_jsonl,
)


def _parse_client_result(stdout: str) -> dict[str, str | None]:
    res: dict[str, str | None] = {"outcome": None, "reason": None, "detail": None}
    if "===RESULT===" not in stdout:
        return res
    for line in stdout.split("===RESULT===", 1)[1].splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k in res:
            res[k] = v.strip()
    return res


def _run_harness_once(
    case: str,
    version: str,
    plan_text: str,
    *,
    mode: str = "fault",
    timeout_s: int = 45,
) -> dict[str, Any]:
    ver_cfg = VERSION_CONFIGS[version]
    case_cfg = CASE_CLASSES[case]
    run_id = f"m2ver-{case}-{version}-{mode}"
    workdir = Path(tempfile.gettempdir()) / "wu-m2-verify" / f"{run_id}-{int(time.time() * 1000)}"
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        plan_file = workdir / "plan.txt"
        plan_file.write_text(plan_text, encoding="utf-8")
        server_log = workdir / "server.jsonl"
        agent_log = workdir / "agent.jsonl"

        server_cp = str((HARNESS_DIR / "build" / "classes" / "fault-server").resolve())
        server = subprocess.Popen(
            [
                str(_jdk_java()),
                "-cp", server_cp,
                "cn.wu.faultsvr.FixedHttpServer",
                "--plan", str(plan_file),
                "--log", str(server_log),
                "--run", run_id,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        port: int | None = None
        try:
            line = server.stdout.readline() if server.stdout else ""
            if line.startswith("LISTENING|port="):
                port = int(line.strip().split("=", 1)[1])
        except Exception:
            port = None
        if port is None:
            server.kill()
            server.communicate(timeout=5)
            return {"env_error": "server_boot_failed", "server_events": [], "agent_events": []}

        hooks_copy = workdir / "hooks.txt"
        shutil.copy(ver_cfg["hooks"], hooks_copy)
        family = ver_cfg["family"]
        client_cp = os.pathsep.join(
            str(p)
            for p in (
                HARNESS_DIR / "build" / "classes" / f"cases-{family}",
                ver_cfg["jar"],
                ver_cfg["okio"],
                HARNESS_DIR / "build" / "classes" / "agent",
                LIB_DIR / "asm-9.7.jar",
            )
        )
        agent_arg = f"out={agent_log.name},run={run_id},ver={version},hooks={hooks_copy.name}"
        client_cmd = [
            str(_jdk_java()),
            *JVM_OPENS,
            f"-javaagent:{HARNESS_DIR / 'build' / 'agent.jar'}={agent_arg}",
            "-cp", client_cp,
            case_cfg[family],
            str(port),
            mode,
        ]
        timed_out = False
        stdout = ""
        try:
            proc = subprocess.run(
                client_cmd,
                cwd=workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            stdout = proc.stdout
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            time.sleep(0.1)
            server.terminate()
            try:
                server.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.communicate(timeout=5)

        return {
            "env_error": "client_timeout" if timed_out else None,
            "client": _parse_client_result(stdout),
            "server_events": _read_jsonl(server_log),
            "agent_events": _read_jsonl(agent_log),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _fault_activated(
    server_events: list[dict[str, Any]],
    agent_events: list[dict[str, Any]],
    injection_point: dict[str, Any],
    fault_plan: dict[str, Any],
) -> bool:
    target_logical = injection_point["logical"]
    target_attempt = injection_point["attempt"]
    boundary = str(injection_point.get("boundary") or "")
    ftype = str(fault_plan.get("fault_type") or "")

    # Client-side connect fault (e.g. C2 dead route): never reaches FixedHttpServer;
    # confirm activation via CONNECT + RECOVER_EXCEPTION on the target logical/attempt.
    if boundary == "during_connect":
        saw_connect = any(
            e.get("ev") == "CONNECT"
            and str(e.get("logical")) == target_logical
            and int(e.get("attempt", 0)) == target_attempt
            for e in agent_events
        )
        saw_recover_ex = any(
            e.get("ev") == "RECOVER_EXCEPTION"
            and str(e.get("logical")) == target_logical
            and int(e.get("attempt", 0)) == target_attempt
            for e in agent_events
        )
        return saw_connect and saw_recover_ex

    expected_prefix = {
        "withhold_response": "withhold",
        "close_connection": "close",
        "reply_status": f"status({fault_plan.get('status')})",
        "truncate_response": "truncate",
    }.get(ftype, ftype)

    for ev in server_events:
        if ev.get("ev") != "request":
            continue
        if str(ev.get("logical")) == target_logical and int(ev.get("attempt", 0)) == target_attempt:
            action = str(ev.get("plan_action", ""))
            if action.startswith(expected_prefix):
                return True
    return False


def _extract_side_observable_signature(run_res: dict[str, Any], logical: str) -> dict[str, Any]:
    agent_events = run_res.get("agent_events") or []
    reqs = [
        e for e in (run_res.get("server_events") or [])
        if e.get("ev") == "request" and str(e.get("logical")) == logical
    ]
    recover_decisions = [
        e.get("detail") for e in agent_events
        if e.get("ev") == "RECOVER_RESULT" and str(e.get("logical")) == logical
    ]
    followup_decisions = [
        e.get("detail") for e in agent_events
        if e.get("ev") == "FOLLOWUP_RESULT" and str(e.get("logical")) == logical
    ]
    auth_called = [
        e.get("detail") for e in agent_events
        if e.get("ev") == "AUTH_CALLED" and str(e.get("logical")) == logical
    ]
    client = run_res.get("client") or {}
    return {
        "server_request_count": len(reqs),
        "client_outcome": client.get("outcome"),
        "client_reason": client.get("reason"),
        "client_detail": client.get("detail"),
        "recover_decisions": recover_decisions,
        "followup_decisions": followup_decisions,
        "auth_called": auth_called,
    }


def _external_observable_view(sig: dict[str, Any]) -> dict[str, Any]:
    """Return only externally observable fields, excluding internal recover/followup events."""
    return {
        "server_request_count": sig.get("server_request_count"),
        "client_outcome": sig.get("client_outcome"),
        "client_reason": sig.get("client_reason"),
        "auth_called": list(sig.get("auth_called") or []),
    }


def _side_escaped_exception(sig: dict[str, Any]) -> bool | None:
    """Infer whether a client execution surfaced an uncaught exception from Harness output."""
    reason = str(sig.get("client_reason") or "").lower()
    detail = str(sig.get("client_detail") or "").lower()
    if not reason and not detail:
        return None
    if (
        "exception" in detail
        or "exception" in reason
        or "timeout_surfaced" in reason
        or "timed_out" in reason
    ):
        return True
    if any(
        tok in reason
        for tok in ("succeeded", "returned", "resent", "invoked", "200", "408", "407")
    ):
        return False
    return None


def _evaluate_predicted_difference(
    goal: dict[str, Any],
    old_sig: dict[str, Any],
    new_sig: dict[str, Any],
) -> tuple[bool, str | None, dict[str, Any]]:
    """Verify actual replay observables against goal.observed_difference (category, target, direction).

    Never treats reverse direction, internal-event-only differences, or missing observations as a match.
    """
    errors = validate_observed_difference(goal)
    if errors:
        return False, "MODEL_MISMATCH", {"reason": "invalid_observed_difference", "errors": errors}

    obs_diff = goal["observed_difference"]
    category = obs_diff["category"]
    unit = obs_diff["unit"]
    old_val = obs_diff["old_value"]
    new_val = obs_diff["new_value"]

    if category == "RETRY_COUNT":
        # A connect fault can be activated by agent events alone. A missing
        # request log cannot certify a measured zero for either version.
        if not old_sig["server_request_count"] or not new_sig["server_request_count"]:
            return False, "INSUFFICIENT_OBSERVATION", {
                "category": category,
                "reason": "missing_server_events",
            }
        offset = goal["injection_point"]["attempt"] if unit == "additional_sends" else 0
        exp_old, exp_new = offset + old_val, offset + new_val
        act_old = int(old_sig["server_request_count"])
        act_new = int(new_sig["server_request_count"])
        detail = {
            "category": category,
            "target": obs_diff["target"],
            "unit": unit,
            "expected": {"old": exp_old, "new": exp_new},
            "actual": {"old": act_old, "new": act_new},
        }
        if exp_old == exp_new:
            return False, "MODEL_MISMATCH", {**detail, "reason": "expected_no_retry_diff"}
        if act_old == exp_old and act_new == exp_new:
            return True, None, {**detail, "reason": "exact_match"}
        if act_old == act_new:
            return False, "MODEL_MISMATCH", {**detail, "reason": "no_retry_count_diff"}
        exp_dir = 1 if exp_new > exp_old else -1
        act_dir = 1 if act_new > act_old else -1
        if exp_dir != act_dir:
            return False, "DIRECTION_MISMATCH", {**detail, "reason": "reversed_direction"}
        return False, "MODEL_MISMATCH", {**detail, "reason": "count_magnitude_mismatch"}

    if category == "AUTHENTICATOR_CHOICE":
        exp_old_seq = [x.lower() for x in old_val]
        exp_new_seq = [x.lower() for x in new_val]
        if any(not isinstance(x, str) or not x.strip()
               for sig in (old_sig, new_sig) for x in sig["auth_called"]):
            return False, "INSUFFICIENT_OBSERVATION", {"reason": "missing_auth_called_detail"}
        act_old_seq = [x.lower() for x in old_sig["auth_called"]]
        act_new_seq = [x.lower() for x in new_sig["auth_called"]]
        detail = {
            "category": category,
            "target": obs_diff["target"],
            "unit": unit,
            "expected": {"old": exp_old_seq, "new": exp_new_seq},
            "actual": {"old": act_old_seq, "new": act_new_seq},
        }
        if (
            (not act_old_seq and not act_new_seq)
            or (exp_old_seq and not act_old_seq)
            or (exp_new_seq and not act_new_seq)
        ):
            return False, "INSUFFICIENT_OBSERVATION", {
                **detail,
                "reason": "missing_auth_called_events",
            }
        if exp_old_seq == exp_new_seq:
            return False, "MODEL_MISMATCH", {**detail, "reason": "expected_no_auth_diff"}
        if act_old_seq == exp_old_seq and act_new_seq == exp_new_seq:
            return True, None, {**detail, "reason": "exact_match"}
        if act_old_seq == act_new_seq:
            return False, "MODEL_MISMATCH", {**detail, "reason": "no_auth_choice_diff"}
        if act_old_seq == exp_new_seq and act_new_seq == exp_old_seq:
            return False, "DIRECTION_MISMATCH", {**detail, "reason": "reversed_direction"}
        return False, "MODEL_MISMATCH", {**detail, "reason": "auth_sequence_mismatch"}

    if category == "EXCEPTION_PROPAGATION":
        act_old_ex = _side_escaped_exception(old_sig)
        act_new_ex = _side_escaped_exception(new_sig)
        if act_old_ex is None or act_new_ex is None:
            return False, "INSUFFICIENT_OBSERVATION", {
                "category": category,
                "reason": "indeterminate_client_exception",
            }
        exp_old_ex = bool(old_val)
        exp_new_ex = bool(new_val)
        detail = {
            "category": category,
            "target": obs_diff["target"],
            "unit": unit,
            "expected_escaped": {"old": exp_old_ex, "new": exp_new_ex},
            "actual_escaped": {"old": act_old_ex, "new": act_new_ex},
        }
        if exp_old_ex == exp_new_ex:
            return False, "INSUFFICIENT_OBSERVATION", {
                **detail,
                "reason": "exception_type_distinction_unobservable",
            }
        if act_old_ex == exp_old_ex and act_new_ex == exp_new_ex:
            return True, None, {**detail, "reason": "direction_match"}
        if act_old_ex == act_new_ex:
            return False, "MODEL_MISMATCH", {**detail, "reason": "no_exception_propagation_diff"}
        if act_old_ex == exp_new_ex and act_new_ex == exp_old_ex:
            return False, "DIRECTION_MISMATCH", {**detail, "reason": "reversed_direction"}
        return False, "MODEL_MISMATCH", detail

    if category == "FALLBACK_SLICE_PROBE":
        ext_old = _external_observable_view(old_sig)
        ext_new = _external_observable_view(new_sig)
        if ext_old != ext_new:
            return True, None, {"category": category, "reason": "external_probe_diff"}
        return False, "MODEL_MISMATCH", {"category": category, "reason": "no_external_diff"}

    if category == "RESOURCE_RELEASE":
        actual = [sig.get("resource_trace", {}).get("resource_actions") for sig in (old_sig, new_sig)]
        if all(isinstance(v, list) for v in actual):
            detail = dict(category=category, target=obs_diff["target"], unit=unit,
                          expected=dict(old=old_val, new=new_val), actual=dict(old=actual[0], new=actual[1]))
            if actual[0] == actual[1] or old_val == new_val:
                return False, "MODEL_MISMATCH", dict(detail, reason="no_resource_difference")
            if actual == [old_val, new_val]:
                return True, None, dict(detail, reason="exact_match")
            if actual == [new_val, old_val]:
                return False, "DIRECTION_MISMATCH", dict(detail, reason="reversed_direction")
            return False, "MODEL_MISMATCH", dict(detail, reason="different_resource_sequence")

    # Uninstrumented resource actions and unsupported observables.
    return False, "INSUFFICIENT_OBSERVATION", {
        "category": category,
        "target": obs_diff.get("target"),
        "reason": "observable_not_instrumented_in_harness",
    }


def evaluate_replay_verification(
    goal: dict[str, Any],
    old_run: dict[str, Any],
    new_run: dict[str, Any],
    *,
    replay_case: str,
    old_label: str,
    new_label: str,
) -> dict[str, Any]:
    """Evaluate OLD and NEW replay outputs against a goal's fault_plan and observed_difference."""
    fault_plan = goal.get("fault_plan")
    inj = goal.get("injection_point")
    if not fault_plan or not valid_request_coordinate(inj):
        return {
            "executed": False,
            "injection_activated": False,
            "old_injection_activated": False,
            "new_injection_activated": False,
            "observed_diff_matched": False,
            "no_observable_diff": None,
            "failure_reason": "NO_EXECUTABLE_FAULT_PLAN",
        }

    if old_run.get("env_error") or new_run.get("env_error"):
        return {
            "executed": True,
            "injection_activated": False,
            "old_injection_activated": False,
            "new_injection_activated": False,
            "observed_diff_matched": False,
            "no_observable_diff": None,
            "failure_reason": "ENV_ERROR",
            "replay_case": replay_case,
            "versions": {"old": old_label, "new": new_label},
            "detail": {
                "old_env_error": old_run.get("env_error"),
                "new_env_error": new_run.get("env_error"),
            },
        }

    old_act = _fault_activated(
        old_run.get("server_events") or [],
        old_run.get("agent_events") or [],
        inj,
        fault_plan,
    )
    new_act = _fault_activated(
        new_run.get("server_events") or [],
        new_run.get("agent_events") or [],
        inj,
        fault_plan,
    )
    activated = old_act and new_act

    logical = inj["logical"]
    old_sig = _extract_side_observable_signature(old_run, logical)
    new_sig = _extract_side_observable_signature(new_run, logical)
    no_observable_diff = _external_observable_view(old_sig) == _external_observable_view(new_sig)
    if activated and replay_case == "HC5_CONNECT" and goal["observed_difference"]["category"] == "RESOURCE_RELEASE":
        from hc5.trace import observe
        for sig, run in ((old_sig, old_run), (new_sig, new_run)):
            try:
                sig["resource_trace"] = observe(run, inj, fault_plan)
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                sig["resource_trace_error"] = str(exc)
        if "resource_trace" in old_sig and "resource_trace" in new_sig:
            no_observable_diff = old_sig["resource_trace"]["resource_actions"] == new_sig["resource_trace"]["resource_actions"]

    if not activated:
        diff_matched = False
        failure_reason: str | None = "INJECTION_NOT_ACTIVATED"
        comparison: dict[str, Any] = {
            "reason": "injection_not_activated",
            "old_activated": old_act,
            "new_activated": new_act,
        }
    else:
        diff_matched, failure_reason, comparison = _evaluate_predicted_difference(goal, old_sig, new_sig)
        if failure_reason == "INSUFFICIENT_OBSERVATION":
            no_observable_diff = None

    return {
        "executed": True,
        "injection_activated": activated,
        "old_injection_activated": old_act,
        "new_injection_activated": new_act,
        "observed_diff_matched": diff_matched,
        "no_observable_diff": no_observable_diff,
        "failure_reason": failure_reason,
        "comparison": comparison,
        "replay_case": replay_case,
        "versions": {"old": old_label, "new": new_label},
        "old_observable": old_sig,
        "new_observable": new_sig,
    }


def backfill_verifications(
    test_goals_doc: dict[str, Any],
    verifications_by_goal_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Backfill goal.verification by goal_id within one batch and recompute summary via joint_solver."""
    goals = test_goals_doc.get("goals") or []
    by_id = {str(g.get("goal_id")): g for g in goals if g.get("goal_id")}
    missing_ids = [gid for gid in verifications_by_goal_id if gid not in by_id]
    if missing_ids:
        raise KeyError(f"Unknown goal_id(s) not present in test_goals_doc: {missing_ids}")

    diagnostics = test_goals_doc.setdefault("diagnostics", [])
    existing_not_act = {
        d.get("goal_id")
        for d in diagnostics
        if d.get("code") == "REPLAY_INJECTION_NOT_ACTIVATED"
    }

    for gid, verif in verifications_by_goal_id.items():
        goal = by_id[gid]
        goal["verification"] = copy.deepcopy(verif)
        if verif.get("executed") and not verif.get("injection_activated") and gid not in existing_not_act:
            diagnostics.append(
                {
                    "code": "REPLAY_INJECTION_NOT_ACTIVATED",
                    "goal_id": gid,
                    "message": (
                        f"Fault plan for {gid} was not activated on "
                        f"{verif.get('replay_case') or 'harness'}"
                    ),
                }
            )
            existing_not_act.add(gid)

    test_goals_doc["summary"] = compute_summary(goals)
    return test_goals_doc


def select_representative_goal_ids(
    goals: list[dict[str, Any]],
    *,
    only_sat: bool = False,
) -> list[str]:
    """Pick one representative goal_id per unique (injection_point, fault_plan, observed_difference)."""
    selected: list[str] = []
    seen_sigs: set[str] = set()
    for g in goals:
        if only_sat and g.get("solver_status") != "SAT":
            continue
        if not g.get("fault_plan") or not g.get("injection_point"):
            continue
        gid = g.get("goal_id")
        if not gid:
            continue
        sig = sha256_json(
            {
                "injection_point": g.get("injection_point"),
                "fault_plan": g.get("fault_plan"),
                "observed_difference": g.get("observed_difference"),
            }
        )
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        selected.append(str(gid))
    return selected


def verify_goal_on_harness(
    goal: dict[str, Any],
    case: str,
    old_version: str,
    new_version: str,
) -> dict[str, Any]:
    """Execute one goal's fault_plan on OLD and NEW Harness versions and return verification dict."""
    fault_plan = goal.get("fault_plan")
    inj = goal.get("injection_point")
    if not fault_plan or not valid_request_coordinate(inj):
        return {
            "executed": False,
            "injection_activated": False,
            "old_injection_activated": False,
            "new_injection_activated": False,
            "observed_diff_matched": False,
            "no_observable_diff": None,
            "failure_reason": "NO_EXECUTABLE_FAULT_PLAN",
        }

    if case == "C2" and str(inj.get("boundary") or "") == "during_connect":
        plan_text = '* * normal 200 "pong"\n'
    else:
        plan_text = fault_plan_to_server_text(
            fault_plan,
            inj,
            include_seed_l0=(case == "C1"),
        )
    old_run = _run_harness_once(case, old_version, plan_text, mode="fault")
    new_run = _run_harness_once(case, new_version, plan_text, mode="fault")
    return evaluate_replay_verification(
        goal,
        old_run,
        new_run,
        replay_case=case,
        old_label=old_version,
        new_label=new_version,
    )


def verify_test_goals_on_harness(
    test_goals_doc: dict[str, Any],
    *,
    case: str,
    old_version: str,
    new_version: str,
    only_executable: bool = True,
    goal_ids: set[str] | list[str] | None = None,
    deduplicate_plans: bool = False,
) -> dict[str, Any]:
    """Verify selected goals in test_goals_doc on Harness, backfill by goal_id, and recompute summary."""
    goals = test_goals_doc.get("goals") or []
    selected_ids: set[str] | None = set(goal_ids) if goal_ids is not None else None
    if selected_ids is None and deduplicate_plans:
        selected_ids = set(select_representative_goal_ids(goals))

    verifs: dict[str, dict[str, Any]] = {}
    for goal in goals:
        gid = goal.get("goal_id")
        if not gid:
            continue
        if selected_ids is not None and gid not in selected_ids:
            continue
        if only_executable and (not goal.get("fault_plan") or not goal.get("injection_point")):
            continue
        verifs[str(gid)] = verify_goal_on_harness(goal, case, old_version, new_version)

    return backfill_verifications(test_goals_doc, verifs)


def _run_jar_once(
    *,
    jar_path: Path,
    okio_path: Path,
    hooks_path: Path,
    plan_text: str,
    client_class: str = "cn.wu.cases.v3.C1CommitDriver",
    family: str = "v3",
    mode: str = "fault",
    label: str = "commit",
    timeout_s: int = 45,
) -> dict[str, Any]:
    run_id = f"m2jarver-{label}-{mode}"
    workdir = Path(tempfile.gettempdir()) / "wu-m2-verify" / f"{run_id}-{int(time.time() * 1000)}"
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        plan_file = workdir / "plan.txt"
        plan_file.write_text(plan_text, encoding="utf-8")
        server_log = workdir / "server.jsonl"
        agent_log = workdir / "agent.jsonl"

        server_cp = str((HARNESS_DIR / "build" / "classes" / "fault-server").resolve())
        server = subprocess.Popen(
            [
                str(_jdk_java()),
                "-cp", server_cp,
                "cn.wu.faultsvr.FixedHttpServer",
                "--plan", str(plan_file),
                "--log", str(server_log),
                "--run", run_id,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        port: int | None = None
        try:
            line = server.stdout.readline() if server.stdout else ""
            if line.startswith("LISTENING|port="):
                port = int(line.strip().split("=", 1)[1])
        except Exception:
            port = None
        if port is None:
            server.kill()
            server.communicate(timeout=5)
            return {"env_error": "server_boot_failed", "server_events": [], "agent_events": []}

        hooks_copy = workdir / "hooks.txt"
        shutil.copy(hooks_path, hooks_copy)
        client_cp = os.pathsep.join(
            str(p)
            for p in (
                HARNESS_DIR / "build" / "classes" / f"cases-{family}",
                jar_path.resolve(),
                okio_path.resolve(),
                HARNESS_DIR / "build" / "classes" / "agent",
                LIB_DIR / "asm-9.7.jar",
            )
        )
        agent_arg = f"out={agent_log.name},run={run_id},ver={label},hooks={hooks_copy.name}"
        client_cmd = [
            str(_jdk_java()),
            *JVM_OPENS,
            f"-javaagent:{HARNESS_DIR / 'build' / 'agent.jar'}={agent_arg}",
            "-cp", client_cp,
            client_class,
            str(port),
            mode,
        ]
        timed_out = False
        stdout = ""
        try:
            proc = subprocess.run(
                client_cmd,
                cwd=workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            stdout = proc.stdout
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            time.sleep(0.1)
            server.terminate()
            try:
                server.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.communicate(timeout=5)

        return {
            "env_error": "client_timeout" if timed_out else None,
            "client": _parse_client_result(stdout),
            "server_events": _read_jsonl(server_log),
            "agent_events": _read_jsonl(agent_log),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def verify_goal_on_jars(
    goal: dict[str, Any],
    *,
    old_jar: Path,
    new_jar: Path,
    old_hooks: Path,
    new_hooks: Path,
    okio_jar: Path,
    old_label: str = "old",
    new_label: str = "new",
    include_seed_l0: bool = True,
    client_class: str = "cn.wu.cases.v3.C1CommitDriver",
    family: str = "v3",
) -> dict[str, Any]:
    """Execute one goal's fault_plan directly on explicit commit-level OLD and NEW JARs."""
    fault_plan = goal.get("fault_plan")
    inj = goal.get("injection_point")
    if not fault_plan or not valid_request_coordinate(inj):
        return {
            "executed": False,
            "injection_activated": False,
            "old_injection_activated": False,
            "new_injection_activated": False,
            "observed_diff_matched": False,
            "no_observable_diff": None,
            "failure_reason": "NO_EXECUTABLE_FAULT_PLAN",
        }
    plan_text = fault_plan_to_server_text(fault_plan, inj, include_seed_l0=include_seed_l0)
    old_run = _run_jar_once(
        jar_path=old_jar,
        okio_path=okio_jar,
        hooks_path=old_hooks,
        plan_text=plan_text,
        client_class=client_class,
        family=family,
        label=old_label,
    )
    new_run = _run_jar_once(
        jar_path=new_jar,
        okio_path=okio_jar,
        hooks_path=new_hooks,
        plan_text=plan_text,
        client_class=client_class,
        family=family,
        label=new_label,
    )
    return evaluate_replay_verification(
        goal,
        old_run,
        new_run,
        replay_case=client_class.rsplit(".", 1)[-1],
        old_label=old_label,
        new_label=new_label,
    )


def verify_test_goals_on_jars(
    test_goals_doc: dict[str, Any],
    *,
    old_jar: Path,
    new_jar: Path,
    old_hooks: Path,
    new_hooks: Path,
    okio_jar: Path,
    old_label: str = "old",
    new_label: str = "new",
    include_seed_l0: bool = True,
    client_class: str = "cn.wu.cases.v3.C1CommitDriver",
    family: str = "v3",
    only_executable: bool = True,
    goal_ids: set[str] | list[str] | None = None,
    deduplicate_plans: bool = False,
) -> dict[str, Any]:
    """Verify selected goals on commit-level JARs, backfill by goal_id, and recompute summary."""
    goals = test_goals_doc.get("goals") or []
    selected_ids: set[str] | None = set(goal_ids) if goal_ids is not None else None
    if selected_ids is None and deduplicate_plans:
        selected_ids = set(select_representative_goal_ids(goals))

    verifs: dict[str, dict[str, Any]] = {}
    for goal in goals:
        gid = goal.get("goal_id")
        if not gid:
            continue
        if selected_ids is not None and gid not in selected_ids:
            continue
        if only_executable and (not goal.get("fault_plan") or not goal.get("injection_point")):
            continue
        verifs[str(gid)] = verify_goal_on_jars(
            goal,
            old_jar=old_jar,
            new_jar=new_jar,
            old_hooks=old_hooks,
            new_hooks=new_hooks,
            okio_jar=okio_jar,
            old_label=old_label,
            new_label=new_label,
            include_seed_l0=include_seed_l0,
            client_class=client_class,
            family=family,
        )

    return backfill_verifications(test_goals_doc, verifs)
