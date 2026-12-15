"""Build a controlled two-version Java input through frozen M1. No source changes to M1."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

M2 = Path(__file__).resolve().parents[1]
ROOT = M2.parents[1]
METHOD = "Demo#request(I)I"
HOOK = dict(logical="L1", attempt=1, stage="READ_RESP", boundary_candidates=["after_request_body_read"])
MODEL = {
    "context": dict(logical="L1", attempt=1, stage="SEND_REQ"),
    "parameters": {METHOD: {"0": dict(name="u_read_timeout_ms", role="INPUT", origin="client.readTimeout")}},
    "calls": {
        "Demo#send(I)V": dict(event_only=True, effect=dict(kind="SEND_REQUEST", method="POST")),
        "Demo#read()V": dict(fault=dict(kind="exception", name="z_io", origin="read.exception",
                                      exceptions=["java.net.SocketTimeoutException", "java.io.EOFException"],
                                      hook=HOOK))
    }
}
SOURCE = """import java.io.*;
import java.net.SocketTimeoutException;
public final class Demo {
    boolean enabled;
    static void send(int threshold) {}
    static void read() throws IOException {}
    static boolean positive(int value) { return value > 0; }
    public int request(int ms) throws IOException {
        if (!positive(ms) || ms != 250) return -1;
        int threshold = THRESHOLD;
        send(threshold);
        try { read(); }
        catch (SocketTimeoutException e) {
            if (enabled && ms >= threshold) {
                send(threshold);
                return 200;
            }
            throw e;
        }
        catch (IOException e) { return 503; }
        return 200;
    }
}
"""


def write(path, doc):
    path.write_bytes((json.dumps(doc, indent=2, ensure_ascii=False)+"\n").encode())


def build(folder):
    folder.mkdir(parents=True, exist_ok=True)
    loc = dict(path="Demo.java", binary_class_name="Demo", method_name="request",
               method_descriptor="(I)I", line=10)
    change = dict(id="c1", scope="CODE", kind="UPDATE", old_location=loc, new_location=loc,
                  match_basis="CONTROLLED_PROBE")
    doc = dict(schema_version=1, changes=[change], statement_mappings=[], diagnostics=[])
    runtime = dict(schema_version=1, source="MOCK_FIXTURE", seed_test_id="demo", states=[], diagnostics=[])
    javac = str(Path(os.environ["JAVA_HOME"])/"bin/javac") if os.getenv("JAVA_HOME") else "javac"
    for side, threshold in (("old", 5001), ("new", 1)):
        src = folder/"Demo.java"
        src.write_bytes(SOURCE.replace("THRESHOLD", str(threshold)).encode())
        subprocess.run([javac, "--release", "8", "-g", "-proc:none", "-d", folder, src], check=True)
        jar = folder/(side+".jar")
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr(zipfile.ZipInfo("Demo.class"), (folder/"Demo.class").read_bytes())
        meta = dict(commit_sha=sha256(src.read_bytes()).hexdigest(), jar_sha256=sha256(jar.read_bytes()).hexdigest(),
                    jdk="javac --release 8", build_source="Synthetic fixture; commit_sha is source SHA256", adaptation=[])
        doc[side+"_version"] = runtime[side+"_version"] = meta
        for logical in ("L0", "L1"):
            runtime["states"].append(dict(side=side.upper(), logical=logical, attempt=1, stage="SEND_REQ",
                capture_location=dict(class_name="Demo", method_name="request", descriptor="(I)I"),
                bindings=[dict(origin="THIS_FIELD", owner_class="Demo", field_name="enabled", jvm_type="Z",
                               value_kind="BOOL", value=logical == "L1")]))
    write(folder/"runtime_states.json", runtime)
    write(folder/"model.json", MODEL)
    write(folder/"change_set.json", doc)
    subprocess.run([sys.executable, ROOT/"work/m1/analyze_changes.py", "--change-set", folder/"change_set.json",
                    "--old-jar", folder/"old.jar", "--new-jar", folder/"new.jar",
                    "--output", folder/"program_analysis.json", "--depth", "4"], check=True)


def run(folder):
    build(folder)
    args = ["--program-analysis", folder/"program_analysis.json", "--runtime-states", folder/"runtime_states.json"]
    subprocess.run([sys.executable, M2/"extract_paths.py", *args, "--model", folder/"model.json",
                    "--out", folder/"path_summaries.json"], check=True)
    if (M2/"solve_paths.py").is_file():
        subprocess.run([sys.executable, M2/"solve_paths.py", "--path-summaries", folder/"path_summaries.json",
                        "--runtime-states", folder/"runtime_states.json", "--no-fallback-enum",
                        "--out", folder/"test_goals.json"], check=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]) if len(sys.argv)>1 else M2/"out/b-example")
