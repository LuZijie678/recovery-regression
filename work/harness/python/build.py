"""Compile the existing harness with the configured JDK."""

import os
import subprocess

from environment import HARNESS, JARS, LIB, jdk_tool
from make_agent_jar import main as make_agent_jar

CLASSES = HARNESS / "build" / "classes"


def compile_java(source: str, component: str, *options: str) -> None:
    destination = CLASSES / component
    destination.mkdir(parents=True, exist_ok=True)
    sources = sorted((HARNESS / source).rglob("*.java"))
    subprocess.run(
        [str(jdk_tool("javac")), "-encoding", "UTF-8", "-d", str(destination),
         *options, *(str(path) for path in sources)],
        check=True,
    )


def main() -> None:
    asm = LIB / "asm-9.7.jar"
    for dependency in (
        asm, LIB / "okhttp-3.3.0.jar",
        JARS / "okhttp-2.7.5.jar", JARS / "okio-1.6.0.jar",
        JARS / "okhttp-3.2.0.jar", JARS / "okio-1.7.0.jar",
    ):
        if not dependency.is_file():
            raise FileNotFoundError(f"Missing JAR: {dependency}")

    compile_java("fault-server/src", "fault-server")
    compile_java("instrumentation/src", "agent", "-cp", str(asm))
    make_agent_jar()

    for family, okhttp, okio in (("v2", "2.7.5", "1.6.0"), ("v3", "3.2.0", "1.7.0")):
        classpath = os.pathsep.join(map(str, (
            JARS / f"okhttp-{okhttp}.jar", JARS / f"okio-{okio}.jar", CLASSES / "agent",
        )))
        compile_java(f"cases/{family}", f"cases-{family}", "-nowarn", "-cp", classpath)


if __name__ == "__main__":
    main()
