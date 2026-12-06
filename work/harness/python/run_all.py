"""一键跑完关卡 1 与关卡 2：编译 → 矩阵 → 分类 → 阶段对齐。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
PY = sys.executable


def sh(cmd: list[str]) -> None:
    print("$", " ".join(["python", *cmd[1:]]))
    subprocess.run(cmd, check=True, cwd=HARNESS)


def main() -> None:
    sh([PY, "python/build.py"])
    sh([PY, "python/runner.py"])          # 三案例 × 三版本 × 两条件
    latest = sorted(
        p for p in (HARNESS / "runs").iterdir() if p.is_dir() and p.name[0].isdigit()
    )[-1]
    relative_run = latest.relative_to(HARNESS).as_posix()
    sh([PY, "python/result_analysis.py", relative_run])
    sh([PY, "python/stage_align.py", relative_run])
    print(f"\n主仓根目录下的产物目录为 work/harness/{relative_run}")
    print("  summary.md           关卡 1 结果分类")
    print("  align.md             关卡 2 阶段对齐")
    print("  records/<run>/       每次运行的原始证据（客户端输出、服务端事件、agent 事件）")


if __name__ == "__main__":
    main()
