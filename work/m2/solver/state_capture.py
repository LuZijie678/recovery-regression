"""Live runtime state capture orchestrator using the extended Harness StageAgent.

Runs normal (pre-fault) seed executions on OLD and NEW OkHttp versions with the
whitelisted `.states` spec, parses STATE_SNAPSHOT events from agent.jsonl, and
produces a contract-compliant runtime_states.json (source="AGENT_CAPTURE").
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

from .contracts import REPO_ROOT, SCHEMA_VERSION, sha256_file

HARNESS_DIR = REPO_ROOT / "work" / "harness"
ASSETS_DIR = Path(os.environ.get("RECOVERY_ASSETS") or (REPO_ROOT / ".assets")).resolve()
JDK_DIR = Path(os.environ.get("JAVA_HOME") or (ASSETS_DIR / "tools" / "jdk17")).resolve()
JARS_DIR = ASSETS_DIR / "work" / "jars"
LIB_DIR = ASSETS_DIR / "work" / "harness" / "lib"

JVM_OPENS = [
    "--add-opens", "java.base/sun.security.ssl=ALL-UNNAMED",
    "--add-opens", "java.base/java.net=ALL-UNNAMED",
    "--add-opens", "java.base/java.lang=ALL-UNNAMED",
]

VERSION_CONFIGS: dict[str, dict[str, Any]] = {
    "2.7.5": {
        "family": "v2",
        "jar": JARS_DIR / "okhttp-2.7.5.jar",
        "okio": JARS_DIR / "okio-1.6.0.jar",
        "hooks": HARNESS_DIR / "hooks" / "okhttp-2.7.5.hooks",
        "states": HARNESS_DIR / "hooks" / "okhttp-2.7.5.states",
        "commit_sha": "okhttp-2.7.5",
    },
    "3.2.0": {
        "family": "v3",
        "jar": JARS_DIR / "okhttp-3.2.0.jar",
        "okio": JARS_DIR / "okio-1.7.0.jar",
        "hooks": HARNESS_DIR / "hooks" / "okhttp-3.2.0.hooks",
        "states": HARNESS_DIR / "hooks" / "okhttp-3.2.0.states",
        "commit_sha": "okhttp-3.2.0",
    },
    "3.3.0": {
        "family": "v3",
        "jar": LIB_DIR / "okhttp-3.3.0.jar",
        "okio": JARS_DIR / "okio-1.7.0.jar",
        "hooks": HARNESS_DIR / "hooks" / "okhttp-3.3.0.hooks",
        "states": HARNESS_DIR / "hooks" / "okhttp-3.3.0.states",
        "commit_sha": "okhttp-3.3.0",
    },
}

CASE_CLASSES: dict[str, dict[str, str]] = {
    "C1": {
        "v2": "cn.wu.cases.v2.C1PostReadTimeout",
        "v3": "cn.wu.cases.v3.C1PostReadTimeout",
        "normal_plan": 'L0 1 normal 200 "seed connection pool"\nL1 1 normal 200 "ok"\n',
    },
    "C2": {
        "v2": "cn.wu.cases.v2.C2ConnectTimeoutAltRoute",
        "v3": "cn.wu.cases.v3.C2ConnectTimeoutAltRoute",
        "normal_plan": '* * normal 200 "pong"\n',
    },
    "C3": {
        "v2": "cn.wu.cases.v2.C3Status408Retry",
        "v3": "cn.wu.cases.v3.C3Status408Retry",
        "normal_plan": 'L1 1 normal 200 "ok"\n',
    },
    "C4": {
        "v2": "cn.wu.cases.v2.C4ProxyAuth407",
        "v3": "cn.wu.cases.v3.C4ProxyAuth407",
        "normal_plan": 'L1 1 normal 200 "ok"\n',
    },
}


def _jdk_java() -> Path:
    exe = "java.exe" if os.name == "nt" else "java"
    return JDK_DIR / "bin" / exe


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def parse_agent_snapshots(
    agent_events: list[dict[str, Any]],
    side: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract contract states[] records and diagnostics[] from raw agent JSONL events."""
    states: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []

    for ev in agent_events:
        kind = ev.get("ev")
        if kind == "STATE_HOOK_MISSING":
            diagnostics.append(
                {
                    "code": "STATE_HOOK_MISSING",
                    "message": str(ev.get("detail", "")),
                    "side": side,
                    "stage": None,
                }
            )
        elif kind == "AGENT_ERROR":
            diagnostics.append(
                {
                    "code": "AGENT_ERROR",
                    "message": str(ev.get("detail", "")),
                    "side": side,
                    "stage": None,
                }
            )
        elif kind == "STATE_SNAPSHOT":
            bindings = ev.get("bindings") or []
            for b in bindings:
                if b.get("value_kind") == "UNKNOWN":
                    diagnostics.append(
                        {
                            "code": "FIELD_CAPTURE_UNKNOWN",
                            "message": (
                                f"Field {b.get('field_name')} captured as UNKNOWN: {b.get('value')}"
                            ),
                            "side": side,
                            "stage": ev.get("stage"),
                            "logical": ev.get("logical"),
                            "attempt": ev.get("attempt"),
                        }
                    )
            states.append(
                {
                    "side": side,
                    "logical": str(ev.get("logical", "-")),
                    "attempt": int(ev.get("attempt", 0)),
                    "stage": str(ev.get("stage", "UNKNOWN")),
                    "capture_location": ev.get("capture_location", {}),
                    "bindings": bindings,
                }
            )
    return states, diagnostics


def run_side_capture(
    case: str,
    version: str,
    side: str,
    *,
    mode: str = "normal",
    plan_text: str | None = None,
    timeout_s: int = 45,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Run one Harness client version with StageAgent state capture enabled."""
    ver_cfg = VERSION_CONFIGS[version]
    case_cfg = CASE_CLASSES[case]
    run_id = f"m2cap-{case}-{version}-{mode}"

    workdir = Path(tempfile.gettempdir()) / "wu-m2-capture" / f"{run_id}-{int(time.time() * 1000)}"
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        plan_file = workdir / "plan.txt"
        plan_file.write_text(plan_text or case_cfg["normal_plan"], encoding="utf-8")
        server_log = workdir / "server.jsonl"
        agent_log = workdir / "agent.jsonl"

        server_cp = str((HARNESS_DIR / "build" / "classes" / "fault-server").resolve())
        server_cmd = [
            str(_jdk_java()),
            "-cp", server_cp,
            "cn.wu.faultsvr.FixedHttpServer",
            "--plan", str(plan_file),
            "--log", str(server_log),
            "--run", run_id,
        ]
        server = subprocess.Popen(
            server_cmd,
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
            _, err = server.communicate(timeout=5)
            return [], [
                {
                    "code": "CAPTURE_SERVER_BOOT_FAILED",
                    "message": err[-500:],
                    "side": side,
                    "stage": None,
                }
            ], {"version": version, "jar_sha256": sha256_file(ver_cfg["jar"])}

        hooks_copy = workdir / "hooks.txt"
        states_copy = workdir / "states.txt"
        shutil.copy(ver_cfg["hooks"], hooks_copy)
        shutil.copy(ver_cfg["states"], states_copy)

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
        agent_arg = (
            f"out={agent_log.name},run={run_id},ver={version},"
            f"hooks={hooks_copy.name},states={states_copy.name}"
        )
        client_cmd = [
            str(_jdk_java()),
            *JVM_OPENS,
            f"-javaagent:{HARNESS_DIR / 'build' / 'agent.jar'}={agent_arg}",
            "-cp", client_cp,
            case_cfg[family],
            str(port),
            mode,
        ]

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
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            exit_code = -1
        finally:
            time.sleep(0.1)
            server.terminate()
            try:
                server.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.communicate(timeout=5)

        agent_events = _read_jsonl(agent_log)
        states, diags = parse_agent_snapshots(agent_events, side)
        if exit_code != 0:
            diags.append(
                {
                    "code": "CAPTURE_CLIENT_NONZERO_EXIT",
                    "message": f"Client exited with code {exit_code}",
                    "side": side,
                    "stage": None,
                }
            )
        ver_meta = {
            "commit_sha": ver_cfg["commit_sha"],
            "jar_sha256": sha256_file(ver_cfg["jar"]),
        }
        return states, diags, ver_meta
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def capture_runtime_states(
    case: str,
    old_version: str,
    new_version: str,
    *,
    mode: str = "normal",
) -> dict[str, Any]:
    """Capture live OLD + NEW runtime_states.json for a Harness case."""
    old_states, old_diags, old_meta = run_side_capture(case, old_version, "OLD", mode=mode)
    new_states, new_diags, new_meta = run_side_capture(case, new_version, "NEW", mode=mode)
    return {
        "schema_version": SCHEMA_VERSION,
        "source": "AGENT_CAPTURE",
        "old_version": old_meta,
        "new_version": new_meta,
        "seed_test_id": f"harness:{case}:{mode}",
        "states": old_states + new_states,
        "diagnostics": old_diags + new_diags,
    }


def run_side_capture_jar(
    *,
    jar_path: Path,
    okio_path: Path,
    hooks_path: Path,
    states_path: Path,
    commit_sha: str,
    side: str,
    client_class: str = "cn.wu.cases.v3.C1CommitDriver",
    family: str = "v3",
    plan_text: str = 'L0 1 normal 200 "seed connection pool"\nL1 1 normal 200 "ok"\n',
    mode: str = "normal",
    timeout_s: int = 45,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Run StageAgent state capture directly against an explicit commit-level JAR."""
    run_id = f"m2jar-{side.lower()}-{commit_sha[:8]}-{mode}"
    workdir = Path(tempfile.gettempdir()) / "wu-m2-capture" / f"{run_id}-{int(time.time() * 1000)}"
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
            _, err = server.communicate(timeout=5)
            return [], [
                {
                    "code": "CAPTURE_SERVER_BOOT_FAILED",
                    "message": err[-500:],
                    "side": side,
                    "stage": None,
                }
            ], {"commit_sha": commit_sha, "jar_sha256": sha256_file(jar_path)}

        hooks_copy = workdir / "hooks.txt"
        states_copy = workdir / "states.txt"
        shutil.copy(hooks_path, hooks_copy)
        shutil.copy(states_path, states_copy)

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
        agent_arg = (
            f"out={agent_log.name},run={run_id},ver={commit_sha[:10]},"
            f"hooks={hooks_copy.name},states={states_copy.name}"
        )
        client_cmd = [
            str(_jdk_java()),
            *JVM_OPENS,
            f"-javaagent:{HARNESS_DIR / 'build' / 'agent.jar'}={agent_arg}",
            "-cp", client_cp,
            client_class,
            str(port),
            mode,
        ]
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
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            exit_code = -1
        finally:
            time.sleep(0.1)
            server.terminate()
            try:
                server.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.communicate(timeout=5)

        agent_events = _read_jsonl(agent_log)
        states, diags = parse_agent_snapshots(agent_events, side)
        if exit_code != 0:
            diags.append(
                {
                    "code": "CAPTURE_CLIENT_NONZERO_EXIT",
                    "message": f"Client exited with code {exit_code}",
                    "side": side,
                    "stage": None,
                }
            )
        ver_meta = {"commit_sha": commit_sha, "jar_sha256": sha256_file(jar_path)}
        return states, diags, ver_meta
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def capture_runtime_states_from_jars(
    *,
    old_jar: Path,
    new_jar: Path,
    old_commit_sha: str,
    new_commit_sha: str,
    old_hooks: Path,
    new_hooks: Path,
    old_states: Path,
    new_states: Path,
    okio_jar: Path | None = None,
    seed_test_id: str = "harness:C1CommitDriver:normal",
) -> dict[str, Any]:
    """Capture live commit-matched AGENT_CAPTURE runtime_states.json from explicit JARs."""
    okio = okio_jar or (JARS_DIR / "okio-1.6.0.jar")
    o_st, o_dg, o_meta = run_side_capture_jar(
        jar_path=old_jar,
        okio_path=okio,
        hooks_path=old_hooks,
        states_path=old_states,
        commit_sha=old_commit_sha,
        side="OLD",
    )
    n_st, n_dg, n_meta = run_side_capture_jar(
        jar_path=new_jar,
        okio_path=okio,
        hooks_path=new_hooks,
        states_path=new_states,
        commit_sha=new_commit_sha,
        side="NEW",
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "source": "AGENT_CAPTURE",
        "old_version": o_meta,
        "new_version": n_meta,
        "seed_test_id": seed_test_id,
        "states": o_st + n_st,
        "diagnostics": o_dg + n_dg,
    }
