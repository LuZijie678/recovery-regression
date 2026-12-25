"""Build the two pinned Apache snapshots and M1 input in an external data directory."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
from urllib.request import urlopen

M1 = Path(__file__).resolve().parents[2]/"m1"
VERSIONS = {"old": ("5.1.2", "67fe69e17e5a4aab8db51ed74cbe8b4c0656e64e"),
            "new": ("5.1.3", "64d662d831408a1c3f82707d97749b0e5bdfa00e")}


def dependencies(base, side):
    version = VERSIONS[side][0]
    return [base/name for name in (f"httpcore5-{version}.jar", f"httpcore5-h2-{version}.jar",
                                    "slf4j-api-1.7.36.jar", "commons-codec-1.15.jar",
                                    "conscrypt-openjdk-uber-2.5.2.jar", "dec-0.1.2.jar")]


def import_m1(project, base):
    """Copy only this pair from the b1213 M1 evidence, leaving its checkout untouched."""
    evidence = project/"work/m1/out/b1213"
    files = {"program_analysis.json.gz": evidence/"pairs/httpclient5_5.1.2_to_5.1.3/program_analysis.json.gz"}
    for side, (version, _) in VERSIONS.items():
        for suffix in (".jar", ".manifest.json"):
            files[side+suffix] = evidence/"builds/httpclient5"/version/("httpclient5-"+version+suffix)
        for dep in dependencies(base, side):
            files[dep.name] = project/".assets/work/jars/blind"/dep.name
    for name, src in files.items():
        dest = base/name
        if not src.is_file():
            raise FileNotFoundError(src)
        if dest.exists() and dest.read_bytes() != src.read_bytes():
            raise ValueError("Existing input differs, choose a new --base: "+name)
    for name, src in files.items():
        if not (base/name).exists():
            shutil.copyfile(src, base/name)


def prepare_inputs(base, fetch):
    """Allow fully offline reproduction. Never overwrite an existing dependency."""
    versions = json.loads((M1.parents[1]/"docs/evidence/m2/ab2.json").read_bytes())["versions"]
    repo = base/"apache"
    if fetch:
        if not repo.exists():
            subprocess.run(["git", "init", "-q", repo], check=True)
        if not (repo/".git").is_dir():
            raise ValueError("Expected a separate checkout at "+str(repo))
        missing = [ref for _, ref in VERSIONS.values()
                   if subprocess.run(["git", "-C", repo, "cat-file", "-e", ref],
                                     stderr=subprocess.DEVNULL).returncode]
        if missing:
            subprocess.run(["git", "-C", repo, "-c", "http.version=HTTP/1.1", "fetch", "--depth=1",
                            "--no-tags", "https://github.com/apache/httpcomponents-client.git", *missing],
                           check=True)
    for side, (v, _) in VERSIONS.items():
        paths = [f"org/apache/httpcomponents/core5/httpcore5/{v}",
                 f"org/apache/httpcomponents/core5/httpcore5-h2/{v}",
                 "org/slf4j/slf4j-api/1.7.36", "commons-codec/commons-codec/1.15",
                 "org/conscrypt/conscrypt-openjdk-uber/2.5.2", "org/brotli/dec/0.1.2"]
        for dep, directory in zip(dependencies(base, side), paths, strict=True):
            expected = versions[side]["dependency_sha256"][dep.name]
            if fetch and not dep.exists():
                with urlopen("https://repo.maven.apache.org/maven2/"+directory+"/"+dep.name, timeout=180) as response:
                    data = response.read()
                if sha256(data).hexdigest() != expected:
                    raise ValueError("Download digest mismatch: "+dep.name)
                dep.write_bytes(data)
            if sha256(dep.read_bytes()).hexdigest() != expected:
                raise ValueError("Local dependency mismatch: "+dep.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--fetch", action="store_true", help="Fetch missing Apache sources and Maven dependencies")
    source.add_argument("--from-m1", type=Path, help="Reuse a local recovery-regression checkout with b1213 evidence")
    args = parser.parse_args()
    base = args.base.resolve()
    base.mkdir(parents=True, exist_ok=True)
    if args.from_m1:
        import_m1(args.from_m1.resolve(), base)
        prepare_inputs(base, False)
        return
    prepare_inputs(base, args.fetch)
    repo = base/"apache"
    cs = ["--repo", repo]
    analysis = []
    for side, (_, commit) in VERSIONS.items():
        jar, manifest = base/(side+".jar"), base/(side+".manifest.json")
        build = ["--repo", repo, "--library", "httpclient5", "--ref", commit,
                 "--jdk", os.environ["JAVA_HOME"], "--output", jar, "--manifest-output", manifest]
        cs.extend(["--"+side, commit, "--"+side+"-manifest", manifest])
        for options in (analysis, cs):
            options.extend(["--"+side+"-jar", jar])
        for dep in dependencies(base, side):
            build.extend(["--classpath", dep])
            for options in (analysis, cs):
                options.extend(["--"+side+"-classpath", dep])
        subprocess.run([sys.executable, M1/"build_library_snapshot.py", *build], check=True)
    changes = base/"change_set.json"
    subprocess.run([sys.executable, M1/"change_set.py", *cs, "--output", changes], check=True)
    subprocess.run([sys.executable, M1/"analyze_changes.py", "--change-set", changes,
                    *analysis, "--depth", "1", "--output", base/"program_analysis.json.gz"], check=True)


if __name__ == "__main__":
    main()
