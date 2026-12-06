"""关卡 1：三案例 × 三版本 × {正常, 故障} 矩阵执行。

一次运行 = 起一个固定故障服务端 + 起一个独立 JVM 加载某一版 okhttp + 收集三方证据
（客户端断言结果、服务端事件、agent 阶段事件）。

产物：runs/<ts>/records/*.json
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from environment import HARNESS, JARS, LIB, REPO, jdk_tool

JAVA = jdk_tool("java")

VERSIONS = {
    "2.7.5": {
        "family": "v2",
        "jar": JARS / "okhttp-2.7.5.jar",
        "okio": JARS / "okio-1.6.0.jar",
        "hooks": HARNESS / "hooks" / "okhttp-2.7.5.hooks",
    },
    "3.2.0": {
        "family": "v3",
        "jar": JARS / "okhttp-3.2.0.jar",
        "okio": JARS / "okio-1.7.0.jar",
        "hooks": HARNESS / "hooks" / "okhttp-3.2.0.hooks",
    },
    "3.3.0": {
        "family": "v3",
        "jar": LIB / "okhttp-3.3.0.jar",
        "okio": JARS / "okio-1.7.0.jar",
        "hooks": HARNESS / "hooks" / "okhttp-3.3.0.hooks",
    },
}

# JDK17 与 2016 年的 okhttp 3.x 之间的适配：Platform 会反射读 sun.security.ssl 的私有字段。
JVM_OPENS = ["--add-opens", "java.base/sun.security.ssl=ALL-UNNAMED"]

CASES = {
    "C1": {
        "class_v2": "cn.wu.cases.v2.C1PostReadTimeout",
        "class_v3": "cn.wu.cases.v3.C1PostReadTimeout",
        "title": "POST 读超时是否重发 (#2394)",
        "plans": {
            "fault": (
                'L0 1 normal 200 "seed connection pool"\n'
                "L1 1 withhold 3000\n"
                'L1 2 normal 200 "third call"\n'
                "* * withhold 3000\n"
            ),
            "normal": (
                'L0 1 normal 200 "seed connection pool"\n'
                'L1 1 normal 200 "ok"\n'
            ),
        },
        # 故障配置必须真的作用在哪一次请求上（注入激活校验）
        "expected_faults": [("L1", 1, "withhold")],
    },
    "C2": {
        "class_v2": "cn.wu.cases.v2.C2ConnectTimeoutAltRoute",
        "class_v3": "cn.wu.cases.v3.C2ConnectTimeoutAltRoute",
        "title": "连接超时换路由 (#1736，对照案例)",
        "plans": {
            "fault": '* * normal 200 "pong"\n',
            "normal": '* * normal 200 "pong"\n',
        },
        "expected_faults": [],
    },
    "C3": {
        "class_v2": "cn.wu.cases.v2.C3Status408Retry",
        "class_v3": "cn.wu.cases.v3.C3Status408Retry",
        "title": "408 后是否重发非幂等 POST",
        "plans": {
            "fault": (
                'L1 1 status 408 "request-timeout"\n'
                'L1 2 normal 200 "second call"\n'
                "* * normal 200 \"ok\"\n"
            ),
            "normal": 'L1 1 normal 200 "ok"\n',
        },
        "expected_faults": [("L1", 1, "status(408)")],
    },
}

CLIENT_TIMEOUT = 90
SERVER_BOOT_TIMEOUT = 20


def cp(*paths: Path) -> str:
    return os.pathsep.join(map(str, paths))


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"ev": "PARSE_ERROR", "raw": line})
    return out


def parse_client_stdout(text: str) -> dict:
    result = {"outcome": None, "reason": None, "detail": None, "raw_tail": text[-2000:]}
    if "===RESULT===" not in text:
        return result
    tail = text.split("===RESULT===", 1)[1]
    for line in tail.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k in ("outcome", "reason", "detail"):
            result[k] = v.strip()
    return result


def run_one(run_dir: Path, case: str, version: str, mode: str) -> dict:
    spec = CASES[case]
    ver = VERSIONS[version]
    run_id = f"{case}-{version}-{mode}"
    case_dir = run_dir / "records" / run_id
    case_dir.mkdir(parents=True, exist_ok=True)

    # 关键：-javaagent 的选项串会被 JVM 按平台编码解码，中文路径会变成乱码目录。
    # 客户端以用例临时目录为工作目录，agent 参数只需 ASCII 文件名。
    workdir = Path(tempfile.gettempdir()) / "wu-harness" / run_dir.name / run_id
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    plan_file = workdir / "plan.txt"
    plan_file.write_text(spec["plans"][mode], encoding="utf-8")
    server_log = workdir / "server.jsonl"
    agent_log = workdir / "agent.jsonl"
    for f in (server_log, agent_log):
        if f.exists():
            f.unlink()

    server_cp = str((HARNESS / "build" / "classes" / "fault-server").resolve())
    server_cmd = [
        str(JAVA), "-cp", server_cp, "cn.wu.faultsvr.FixedHttpServer",
        "--plan", str(plan_file), "--log", str(server_log), "--run", run_id,
    ]
    t0 = time.time()
    server = subprocess.Popen(
        server_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    port = None
    try:
        line = server.stdout.readline()
        if line.startswith("LISTENING|port="):
            port = int(line.strip().split("=", 1)[1])
    except Exception:
        pass
    if port is None:
        server.kill()
        out, err = server.communicate(timeout=10)
        return {
            "run_id": run_id, "case": case, "version": version, "mode": mode,
            "valid": False, "invalid_reason": "server_boot_failed",
            "server_stderr": err[-2000:], "server_stdout": out[-2000:],
        }

    cls = spec["class_v2" if ver["family"] == "v2" else "class_v3"]
    client_cp = cp(
        HARNESS / "build" / "classes" / ("cases-v2" if ver["family"] == "v2" else "cases-v3"),
        ver["jar"], ver["okio"],
        HARNESS / "build" / "classes" / "agent",
        LIB / "asm-9.7.jar",
    )
    hooks_copy = workdir / "hooks.txt"
    shutil.copy(ver["hooks"], hooks_copy)
    agent_arg = f"out={agent_log.name},run={run_id},ver={version},hooks={hooks_copy.name}"
    client_cmd = [
        str(JAVA), *JVM_OPENS,
        f"-javaagent:{HARNESS / 'build' / 'agent.jar'}={agent_arg}",
        "-cp", client_cp, cls, str(port), mode,
    ]

    timed_out = False
    try:
        proc = subprocess.run(
            client_cmd, cwd=workdir, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=CLIENT_TIMEOUT,
        )
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        stdout = (e.stdout or "") if isinstance(e.stdout, str) else ""
        stderr = (e.stderr or "") if isinstance(e.stderr, str) else ""
        code = -1

    elapsed = round(time.time() - t0, 3)
    time.sleep(0.15)
    server.terminate()
    try:
        s_out, s_err = server.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        s_out, s_err = server.communicate(timeout=10)

    client = parse_client_stdout(stdout)
    record = {
        "run_id": run_id,
        "case": case,
        "title": spec["title"],
        "version": version,
        "family": ver["family"],
        "mode": mode,
        "port": port,
        "elapsed_s": elapsed,
        "client": {
            "exit": code,
            "timed_out": timed_out,
            "outcome": client["outcome"],
            "reason": client["reason"],
            "detail": client["detail"],
            "stderr_tail": stderr[-3000:],
            "stdout_tail": stdout[-1500:],
        },
        "server_events": read_jsonl(server_log),
        "agent_events": read_jsonl(agent_log),
        "server_stderr_tail": s_err[-1000:],
    }
    record["valid"] = bool(
        not timed_out and client["outcome"] in ("PASS", "FAIL") and port
    )
    if not record["valid"]:
        record["invalid_reason"] = "client_timeout" if timed_out else "no_client_outcome"
    for f in ("plan.txt", "server.jsonl", "agent.jsonl"):
        src = workdir / f
        if src.exists():
            shutil.copy(src, case_dir / f)
    (case_dir / "record.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return record


def main() -> None:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    run_dir = HARNESS / "runs" / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    versions = sys.argv[1:] or list(VERSIONS)
    records = []
    for case in CASES:
        for version in versions:
            for mode in ("normal", "fault"):
                rec = run_one(run_dir, case, version, mode)
                records.append(rec)
                print(
                    f"{rec['run_id']:<22} valid={str(rec.get('valid')):<5} "
                    f"outcome={str(rec['client'].get('outcome')):<5} "
                    f"reason={rec['client'].get('reason')}"
                )
    (run_dir / "records.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    latest = HARNESS / "runs" / "latest"
    if latest.exists() or latest.is_symlink():
        if latest.is_dir():
            shutil.rmtree(latest)
        else:
            latest.unlink()
    try:
        latest.symlink_to(run_dir.name, target_is_directory=True)
    except (OSError, NotImplementedError):
        (HARNESS / "runs" / "LATEST.txt").write_text(run_dir.name, encoding="utf-8")
    print(f"\nrun dir (repository root): {run_dir.relative_to(REPO).as_posix()}")


if __name__ == "__main__":
    main()
