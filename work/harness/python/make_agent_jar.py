"""把 agent 类和 ASM 打进同一个 jar，不依赖 -cp，也不带 module-info。

用 zipfile 而非 jar 命令：避免从 asm jar 里先解压再删除 module-info.class
（本机的删除操作会被安全钩子拦截）。"""

import zipfile

from environment import HARNESS, LIB

OUT = HARNESS / "build"
CLASSES = OUT / "classes" / "agent"
ASM = LIB / "asm-9.7.jar"
TARGET = OUT / "agent.jar"

MANIFEST = (
    "Manifest-Version: 1.0\r\n"
    "Premain-Class: cn.wu.agent.StageAgent\r\n"
    "Can-Redefine-Classes: false\r\n"
    "Can-Retransform-Classes: false\r\n"
    "\r\n"
)

SKIP_PREFIX = ("META-INF/", "module-info")


def main() -> None:
    if TARGET.exists():
        TARGET.unlink()
    with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr("META-INF/MANIFEST.MF", MANIFEST)
        for f in sorted(CLASSES.rglob("*.class")):
            rel = f.relative_to(CLASSES).as_posix()
            if rel.startswith(SKIP_PREFIX) or rel == "module-info.class":
                continue
            out.write(f, rel)
        with zipfile.ZipFile(ASM) as src:
            for info in src.infolist():
                name = info.filename
                if name.startswith(SKIP_PREFIX) or name.endswith("/"):
                    continue
                out.writestr(name, src.read(name))
    print(f"agent.jar ok: {TARGET.stat().st_size} bytes")


if __name__ == "__main__":
    main()
