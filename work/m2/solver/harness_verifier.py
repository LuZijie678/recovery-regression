"""Controlled Harness replay verifier for M2 test_goals.json.

Executes generated FaultPlans against OLD and NEW OkHttp versions using FixedHttpServer
and StageAgent, checks injection activation and observable behavioral difference, and
backfills goal.verification + summary sat_execution_failed_count / sat_execution_failed_rate.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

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
    target_logical = str(injection_point.get("logical") or "L1")
    target_attempt = int(injection_point.get("attempt") or 1)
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
    reqs = [
        e for e in run_res.get("server_events", [])
        if e.get("ev") == "request" and str(e.get("logical")) == logical
    ]
    recover_decisions = [
        e.get("detail") for e in run_res.get("agent_events", [])
        if e.get("ev") == "RECOVER_RESULT" and str(e.get("logical")) == logical
    ]
    followup_decisions = [
        e.get("detail") for e in run_res.get("agent_events", [])
        if e.get("ev") == "FOLLOWUP_RESULT" and str(e.get("logical")) == logical
    ]
    auth_called = [
        e.get("detail") for e in run_res.get("agent_events", [])
        if e.get("ev") == "AUTH_CALLED" and str(e.get("logical")) == logical
    ]
    client = run_res.get("client") or {}
    return {
        "server_request_count": len(reqs),
        "client_outcome": client.get("outcome"),
        "client_reason": client.get("reason"),
        "recover_decisions": recover_decisions,
        "followup_decisions": followup_decisions,
        "auth_called": auth_called,
    }


def verify_goal_on_harness(
    goal: dict[str, Any],
    case: str,
    old_version: str,
    new_version: str,
) -> dict[str, Any]:
    """Execute one goal's fault_plan on OLD and NEW Harness versions and return verification dict."""
    fault_plan = goal.get("fault_plan")
    inj = goal.get("injection_point")
    if not fault_plan or not inj:
        return {
            "executed": False,
            "injection_activated": False,
            "observed_diff_matched": False,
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

    if old_run.get("env_error") or new_run.get("env_error"):
        return {
            "executed": True,
            "injection_activated": False,
            "observed_diff_matched": False,
            "failure_reason": "ENV_ERROR",
            "detail": {
                "old_env_error": old_run.get("env_error"),
                "new_env_error": new_run.get("env_error"),
            },
        }

    old_act = _fault_activated(old_run["server_events"], old_run["agent_events"], inj, fault_plan)
    new_act = _fault_activated(new_run["server_events"], new_run["agent_events"], inj, fault_plan)
    activated = old_act and new_act

    logical = str(inj.get("logical") or "L1")
    old_sig = _extract_side_observable_signature(old_run, logical)
    new_sig = _extract_side_observable_signature(new_run, logical)

    diff_matched = activated and (old_sig != new_sig)
    failure_reason: str | None = None
    if not activated:
        failure_reason = "INJECTION_NOT_ACTIVATED"
    elif not diff_matched:
        failure_reason = "MODEL_MISMATCH"

    return {
        "executed": True,
        "injection_activated": activated,
        "observed_diff_matched": diff_matched,
        "failure_reason": failure_reason,
        "replay_case": case,
        "versions": {"old": old_version, "new": new_version},
        "old_observable": old_sig,
        "new_observable": new_sig,
    }


def verify_test_goals_on_harness(
    test_goals_doc: dict[str, Any],
    *,
    case: str,
    old_version: str,
    new_version: str,
    only_executable: bool = True,
) -> dict[str, Any]:
    """Verify goals in test_goals_doc on Harness and recompute summary calibration stats."""
    for goal in test_goals_doc.get("goals") or []:
        if only_executable and (not goal.get("fault_plan") or not goal.get("injection_point")):
            continue
        verif = verify_goal_on_harness(goal, case, old_version, new_version)
        goal["verification"] = verif
        if verif.get("executed") and not verif.get("injection_activated"):
            test_goals_doc.setdefault("diagnostics", []).append(
                {
                    "code": "REPLAY_INJECTION_NOT_ACTIVATED",
                    "goal_id": goal.get("goal_id"),
                    "message": f"Fault plan for {goal.get('goal_id')} was not activated on {case}",
                }
            )
    test_goals_doc["summary"] = compute_summary(test_goals_doc.get("goals") or [])
    return test_goals_doc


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
) -> dict[str, Any]:
    """Execute one goal's fault_plan directly on explicit commit-level OLD and NEW JARs."""
    fault_plan = goal.get("fault_plan")
    inj = goal.get("injection_point")
    if not fault_plan or not inj:
        return {
            "executed": False,
            "injection_activated": False,
            "observed_diff_matched": False,
            "failure_reason": "NO_EXECUTABLE_FAULT_PLAN",
        }
    plan_text = fault_plan_to_server_text(fault_plan, inj, include_seed_l0=include_seed_l0)
    old_run = _run_jar_once(
        jar_path=old_jar, okio_path=okio_jar, hooks_path=old_hooks, plan_text=plan_text, label=old_label
    )
    new_run = _run_jar_once(
        jar_path=new_jar, okio_path=okio_jar, hooks_path=new_hooks, plan_text=plan_text, label=new_label
    )
    if old_run.get("env_error") or new_run.get("env_error"):
        return {
            "executed": True,
            "injection_activated": False,
            "observed_diff_matched": False,
            "failure_reason": "ENV_ERROR",
        }
    old_act = _fault_activated(old_run["server_events"], old_run["agent_events"], inj, fault_plan)
    new_act = _fault_activated(new_run["server_events"], new_run["agent_events"], inj, fault_plan)
    activated = old_act and new_act
    logical = str(inj.get("logical") or "L1")
    old_sig = _extract_side_observable_signature(old_run, logical)
    new_sig = _extract_side_observable_signature(new_run, logical)
    diff_matched = activated and (old_sig != new_sig)
    failure_reason = None if diff_matched else ("INJECTION_NOT_ACTIVATED" if not activated else "MODEL_MISMATCH")
    return {
        "executed": True,
        "injection_activated": activated,
        "observed_diff_matched": diff_matched,
        "failure_reason": failure_reason,
        "replay_case": "C1CommitDriver",
        "versions": {"old": old_label, "new": new_label},
        "old_observable": old_sig,
        "new_observable": new_sig,
    }
