"""Resolve the local assets shared by the historical harness entry points."""

import os
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
REPO = HARNESS.parent.parent
ASSETS = Path(os.environ.get("RECOVERY_ASSETS") or REPO / ".assets").resolve()
JDK = Path(os.environ.get("JAVA_HOME") or ASSETS / "tools" / "jdk17").resolve()
JARS = ASSETS / "work" / "jars"
LIB = ASSETS / "work" / "harness" / "lib"


def jdk_tool(name: str) -> Path:
    executable = name + (".exe" if os.name == "nt" else "")
    return JDK / "bin" / executable
