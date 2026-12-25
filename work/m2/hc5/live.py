"""Single-use, loopback-only HTTP CONNECT experiments. No forwarding or credentials."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from uuid import uuid4

from hc5.prepare import dependencies

HERE = Path(__file__).resolve().parent
M2 = HERE.parent
ASSETS = Path(os.environ.get("RECOVERY_ASSETS") or M2.parents[1]/".assets").resolve()
TOOLS = [ASSETS/"work/harness/lib/asm-9.7.jar", ASSETS/"work/m1/tools/lib/gson-2.8.2.jar"]
BODY = b"proxy-refusal"
CHALLENGE = {"Proxy-Authenticate": 'Basic realm="harness"'}
BOUNDARIES = ("request_received", "after_request_body_read")


def tool(name):
    return Path(os.environ["JAVA_HOME"])/"bin"/(name + (".exe" if os.name == "nt" else ""))


def cp(base, side, agent):
    return os.pathsep.join(map(str, [agent, base/(side+".jar"), *dependencies(base, side), *TOOLS]))


def build(base, out):
    classes = out/"classes"
    classes.mkdir(parents=True, exist_ok=True)
    manifest = out/"MANIFEST.MF"
    manifest.write_bytes(b"Premain-Class: cn.wu.hc5.TunnelAgent\n\n")
    agent = out/"tunnel-agent.jar"
    subprocess.run([tool("javac"), "-encoding", "UTF-8", "-cp", cp(base, "old", classes), "-d", classes,
                    *sorted(HERE.glob("Tunnel*.java"))], check=True)
    subprocess.run([tool("jar"), "cfm", agent, manifest, "-C", classes, "."], check=True)
    return agent


def proxy(conn, status, boundary, headers, keep):
    conn.settimeout(8)
    data = b""
    while b"\r\n\r\n" not in data:
        part = conn.recv(4096)
        if not part or len(data) > 16384:
            raise ValueError("Incomplete CONNECT request")
        data += part
    raw, tail = data.split(b"\r\n\r\n", 1)
    lines = raw.decode("iso-8859-1").split("\r\n")
    if lines[0] != "CONNECT target.example:443 HTTP/1.1":
        raise ValueError(lines[0])
    fields = {k.lower(): v.strip() for k, v in (line.split(":", 1) for line in lines[1:])}
    if tail or int(fields.get("content-length", "0")) or "transfer-encoding" in fields or "proxy-authorization" in fields:
        raise ValueError("Expected one empty, credential-free CONNECT")
    # Both boundaries coincide on the wire for a zero-byte CONNECT body.
    values = {**headers, "Content-Length": str(len(BODY)), "Content-Type": "text/plain",
              "Connection": "keep-alive" if keep else "close"}
    reply = f"HTTP/1.1 {status} Refused\r\n" + "".join(f"{k}: {v}\r\n" for k, v in values.items())
    conn.sendall((reply + "\r\n").encode("ascii") + BODY)
    try:
        if conn.recv(1):
            raise ValueError("Unexpected extra exchange")
        closed = "EOF"
    except ConnectionResetError:
        closed = "RESET"
    return dict(ev="request", logical="L1", attempt=1, method="CONNECT", boundary=boundary,
                request_body_read=boundary == BOUNDARIES[1], body_length=0, response_bytes=len(BODY),
                plan_action=f"status({status})", status=status, headers=headers, keep_alive=keep, peer_close=closed)


def run(base, agent, side, status, boundary=BOUNDARIES[0], headers=None, keep=True, instrument=True):
    headers = headers or {}
    if (side not in ("old", "new") or status not in (403, 407, 408, 503)
            or headers != (CHALLENGE if status == 407 else {}) or boundary not in BOUNDARIES):
        raise ValueError("Unsupported CONNECT scenario")
    run_id = side+"-"+uuid4().hex
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(10)
        opts = ["-javaagent:"+str(agent)] if instrument else []
        cmd = [tool("java"), "-Dab2.run="+run_id, *opts,
               "-cp", cp(base, side, agent), "cn.wu.hc5.TunnelCase", str(server.getsockname()[1])]
        with tempfile.TemporaryFile() as trace, subprocess.Popen(
                cmd, stdout=trace, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as proc:
            try:
                sock, _ = server.accept()
                with sock:
                    event = proxy(sock, status, boundary, headers, keep)
                _, stderr = proc.communicate(timeout=10)
                trace.seek(0)
                stdout = trace.read().decode("utf-8")
            except Exception as exc:
                proc.kill()
                _, stderr = proc.communicate()
                raise RuntimeError(str(exc)+" "+stderr[-900:]) from exc
    if proc.returncode:
        raise RuntimeError(stderr[-1000:])
    events = [json.loads(line[4:]) for line in stdout.splitlines() if line.startswith("AB2 ")]
    client, = [e for e in events if e["ev"] == "client"]
    if not events or events[-1]["ev"] != "finished" or any(e["run"] != run_id for e in events):
        raise ValueError("Unfinished or mixed agent trace")
    return dict(run=run_id, client=client, agent_events=events, server_events=[dict(event, run=run_id)])
