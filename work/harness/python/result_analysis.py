"""关卡 1 的结果分类：按 v4 §8.2 的判定次序把「两版跑出来的结果」落成结论。

输入：runs/<ts>/records.json
输出：同目录 summary.md、classification.json
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
PAIRS = [("2.7.5", "3.2.0"), ("3.2.0", "3.3.0"), ("2.7.5", "3.3.0")]
CASES = ["C1", "C2", "C3"]


def classify(old: str, new: str) -> str:
    """v4 §8.2 的四种组合。"""
    if old == "PASS" and new == "FAIL":
        return "confirmed_regression"
    if old == "PASS" and new == "PASS":
        return "no_regression_observed"
    if old == "FAIL" and new == "FAIL":
        return "both_fail_compare_reasons"
    if old == "FAIL" and new == "PASS":
        return "possible_fix"
    return "unknown"


def server_attempts(record: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for e in record["server_events"]:
        if e.get("ev") == "request":
            out[str(e.get("logical"))].append(e)
    return out


def duplicate_posts(record: dict) -> list[dict]:
    """结构性判据：同一 logical 的非幂等请求被发了不止一次，且请求体相同。"""
    found = []
    for logical, reqs in server_attempts(record).items():
        posts = [r for r in reqs if r.get("method") == "POST"]
        if len(posts) >= 2:
            md5s = {r.get("body_md5") for r in posts}
            found.append({
                "logical": logical,
                "post_count": len(posts),
                "same_body": len(md5s) == 1,
                "body_md5": sorted(md5s),
            })
    return found


def injection_check(record: dict, expected: list[tuple]) -> dict:
    """故障配置是否真的作用在了预期的那一次请求上。"""
    if not expected:
        return {"checked": False, "ok": True, "detail": "no fault expected"}
    got = {(-1, -1)}
    for logical, attempt, prefix in expected:
        hit = [
            e for e in record["server_events"]
            if e.get("ev") == "request"
            and e.get("logical") == logical
            and int(e.get("attempt", -1)) == attempt
            and str(e.get("plan_action", "")).startswith(prefix)
        ]
        if not hit:
            return {
                "checked": True,
                "ok": False,
                "detail": f"未观察到 {logical}#{attempt} 上执行 {prefix}",
            }
    return {"checked": True, "ok": True, "detail": "fault applied at expected attempt"}


def main() -> None:
    run_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else _latest_run()
    records = json.loads((run_dir / "records.json").read_text(encoding="utf-8"))
    index = {(r["case"], r["version"], r["mode"]): r for r in records}

    rows = []
    out = {"run": run_dir.name, "cases": []}
    for case in CASES:
        case_block = {"case": case, "title": index[(case, "2.7.5", "fault")]["title"], "pairs": []}
        normal_ok = all(
            index[(case, v, "normal")]["client"]["outcome"] == "PASS"
            for v in ("2.7.5", "3.2.0", "3.3.0")
            if (case, v, "normal") in index
        )
        for old, new in PAIRS:
            ro = index.get((case, old, "fault"))
            rn = index.get((case, new, "fault"))
            if ro is None or rn is None:
                continue
            expected = _expected_faults(case)
            inj_o = injection_check(ro, expected)
            inj_n = injection_check(rn, expected)
            if not (ro.get("valid") and rn.get("valid")):
                verdict = "invalid_execution"
                reason = "客户端超时或没有产出断言结果"
            elif not (inj_o["ok"] and inj_n["ok"]):
                verdict = "invalid_execution"
                reason = f"注入未按预期生效: {inj_o['detail']} / {inj_n['detail']}"
            elif not normal_ok:
                verdict = "normal_condition_failed"
                reason = "正常条件下已有版本失败，先单独分析，不计入故障回归"
            else:
                verdict = classify(ro["client"]["outcome"], rn["client"]["outcome"])
                reason = "断言判据（M3 适用性未评估）"
            dup = duplicate_posts(rn)
            block = {
                "old": old,
                "new": new,
                "old_outcome": ro["client"]["outcome"],
                "new_outcome": rn["client"]["outcome"],
                "old_reason": ro["client"]["reason"],
                "new_reason": rn["client"]["reason"],
                "verdict": verdict,
                "verdict_reason": reason,
                "injection": {"old": inj_o, "new": inj_n},
                "duplicate_on_new": dup,
                "old_detail": ro["client"]["detail"],
                "new_detail": rn["client"]["detail"],
            }
            case_block["pairs"].append(block)
            rows.append((case, old, new, ro["client"]["outcome"], rn["client"]["outcome"],
                         verdict, dup))
        out["cases"].append(case_block)

    (run_dir / "classification.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (run_dir / "summary.md").write_text(_render(out, rows, index), encoding="utf-8")
    print(f"classification -> {run_dir / 'summary.md'}")


def _expected_faults(case: str) -> list[tuple]:
    sys.path.insert(0, str(HARNESS / "python"))
    from runner import CASES as CASE_SPECS
    return CASE_SPECS[case]["expected_faults"]


def _render(out: dict, rows: list, index: dict) -> str:
    lines = [f"# 关卡 1 结果分类（run {out['run']}）", ""]
    lines.append("## 执行矩阵")
    lines.append("")
    lines.append("| 案例 | 版本 | 正常条件 | 故障条件 | 断言理由（故障） |")
    lines.append("|---|---|---|---|---|")
    for case in CASES:
        for v in ("2.7.5", "3.2.0", "3.3.0"):
            rn = index.get((case, v, "normal"))
            rf = index.get((case, v, "fault"))
            if not rn or not rf:
                continue
            lines.append(
                f"| {case} | {v} | {rn['client']['outcome']} | {rf['client']['outcome']} "
                f"| {rf['client']['reason']} |"
            )
    lines.append("")
    lines.append("## 按 §8.2 判定")
    lines.append("")
    lines.append("| 案例 | 旧版 | 新版 | 旧 | 新 | 结论 | 新版服务端重复 POST |")
    lines.append("|---|---|---|---|---|---|---|")
    for case, old, new, oo, no, verdict, dup in rows:
        dup_s = "无"
        if dup:
            dup_s = "；".join(
                f"{d['logical']}×{d['post_count']}（同体={d['same_body']}）" for d in dup
            )
        lines.append(f"| {case} | {old} | {new} | {oo} | {no} | {verdict} | {dup_s} |")
    lines.append("")
    lines.append("结论名对照：confirmed_regression = 当前适用检查下的新增回归；"
                 "no_regression_observed = 当前测试未发现回归；"
                 "both_fail_compare_reasons = 旧版也失败；possible_fix = 可能修了旧问题；"
                 "invalid_execution = 执行/注入无效，不计作业务结论。")
    lines.append("")
    lines.append("注意：这里只做到「断言判据」，尚未评估断言适用性与变更意图，"
                 "因此 confirmed_regression 仍是候选，不是最终定性。")
    return "\n".join(lines) + "\n"


def _latest_run() -> Path:
    runs = sorted(p for p in (HARNESS / "runs").iterdir() if p.is_dir() and p.name[0].isdigit())
    if not runs:
        raise SystemExit("no run dir")
    return runs[-1]


if __name__ == "__main__":
    main()
