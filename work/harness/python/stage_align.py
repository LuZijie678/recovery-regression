"""关卡 2 的验收：同一业务请求的「阶段」能否在两个版本之间一一对应。

对齐规则（本文件即 SameInjectionPoint 的可操作定义的第一版）：
  - 注入点 = (logical 业务请求, attempt 第几次发送, stage 阶段边界)
  - logical 由被测程序在发起业务请求前声明，两个版本用同一个值；
  - attempt 由两侧各自独立数出来：客户端数 SEND_REQ 的第 k 次，服务端数同一 logical 的第 k 次到达；
  - stage 用规范名（NEW_STREAM / CONNECT / SEND_REQ / READ_RESP / RECOVER / FOLLOWUP），
    具体方法由各版本的 hooks 表映射，因此方法名与类名不同不影响对齐。

三件事分别判定，不合并：
  hook_health   版本加载后钩子是否全部命中（缺一个就说明该版本的方法表过期）
  count_align   两侧 attempt 计数是否一致
  order_align   每次发送是否都早于服务端收到对应请求（因果检查）
"""

from __future__ import annotations

import json
import sys
from collections import OrderedDict
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent

INTERNAL_EVENTS = {
    "AGENT_START", "HOOK_TABLE_LOADED", "HOOK_APPLIED", "HOOK_MISSING", "AGENT_ERROR",
    "STATE_SPEC_LOADED", "STATE_HOOK_APPLIED", "STATE_HOOK_MISSING", "STATE_SNAPSHOT",
    "CALL_BEGIN", "CALL_END", "CLIENT_OUTCOME", "SEED_DONE",
}
# 判定取值类事件：不进阶段链，单独成表
DECISION_EVENTS = {
    "RECOVER_EXCEPTION", "SA_RECOVER_DECISION", "RECOVER_RESULT", "FOLLOWUP_RESULT",
}
STAGE_ORDER = ["LIB_CALL", "SEND_REQ", "CONNECT", "NEW_STREAM", "READ_RESP", "RECOVER", "FOLLOWUP"]
TOLERANCE_MS = 200  # 跨进程时间戳只做粗因果检查，不做严格排序


def client_attempts(record: dict) -> dict[str, "OrderedDict[int, list[str]]"]:
    out: dict[str, OrderedDict] = {}
    for e in record["agent_events"]:
        ev = e.get("ev")
        if ev in INTERNAL_EVENTS:
            continue
        logical = str(e.get("logical"))
        attempt = int(e.get("attempt", 0))
        out.setdefault(logical, OrderedDict()).setdefault(attempt, []).append(str(ev))
    return out


def server_attempts(record: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for e in record["server_events"]:
        if e.get("ev") == "request":
            out.setdefault(str(e.get("logical")), []).append(e)
    return out


def send_events(record: dict, logical: str) -> list[dict]:
    return [
        e for e in record["agent_events"]
        if e.get("ev") == "SEND_REQ" and str(e.get("logical")) == logical
    ]


def evaluate(record: dict) -> dict:
    """一个运行的对齐判定。

    关键约定：只有「已经进到读响应阶段」的发送才可能有服务端对应物。
    连接阶段就失败的发送（C2 的第一条死路由）不会到达服务端，
    这类情况记为 client_side_only，不算计数不一致。
    """
    hooks_missing = [e for e in record["agent_events"] if e.get("ev") == "HOOK_MISSING"]
    hooks_applied = [e for e in record["agent_events"] if e.get("ev") == "HOOK_APPLIED"]
    cli = client_attempts(record)
    srv = server_attempts(record)

    logicals = sorted(set(cli) | set(srv))
    per_logical = []
    all_ok = True
    for lg in logicals:
        sends = send_events(record, lg)
        reqs = srv.get(lg, [])
        chains = cli.get(lg, {})
        delivered = [k for k in sorted(chains) if "READ_RESP" in chains[k]]
        not_delivered = [k for k in sorted(chains) if "READ_RESP" not in chains[k]]
        count_ok = len(delivered) == len(reqs)

        order_ok = True
        mapping = []
        for j, (k, r) in enumerate(zip(delivered, reqs), start=1):
            send = next((s for s in sends if int(s.get("attempt", 0)) == k), None)
            if send and r.get("t", 0) + TOLERANCE_MS < send.get("t", 0):
                order_ok = False
            mapping.append({
                "client_send_index": k,
                "server_arrival_index": j,
                "boundary": plan_boundary(r.get("plan_action")),
            })

        if not reqs and sends:
            verdict = "client_side_only"
        elif count_ok and order_ok:
            verdict = "aligned"
        else:
            verdict = "no_correspondence"

        per_logical.append({
            "logical": lg,
            "client_sends": len(sends),
            "delivered_sends": delivered,
            "client_side_only_sends": not_delivered,
            "server_requests": len(reqs),
            "count_ok": count_ok,
            "order_ok": order_ok,
            "verdict": verdict,
            "mapping": mapping,
            "server_plan": [r.get("plan_action") for r in reqs],
            "server_body_md5": [r.get("body_md5") for r in reqs],
            "client_stages": {str(k): v for k, v in chains.items() if k >= 1},
        })
        all_ok = all_ok and verdict in ("aligned", "client_side_only")

    return {
        "run_id": record["run_id"],
        "case": record["case"],
        "version": record["version"],
        "mode": record["mode"],
        "hook_health": {
            "applied": len(hooks_applied),
            "missing": [e.get("detail") for e in hooks_missing],
            "ok": not hooks_missing and len(hooks_applied) > 0,
        },
        "logicals": per_logical,
        "aligned": all_ok and not hooks_missing,
    }


def plan_boundary(plan_action: str | None) -> str:
    """故障动作落在哪个阶段边界上（第一版粒度：服务端按请求体读完切分）。"""
    if not plan_action:
        return "none"
    if plan_action.startswith("truncate"):
        return "during_response_body"
    if plan_action.startswith(("withhold", "close", "reset")):
        return "after_request_body_read"
    if plan_action.startswith(("normal", "status")):
        return "after_request_body_read"
    return "unknown"


def decisions(record: dict) -> list[dict]:
    """把每版在第 k 次发送上取到的判定值摊平，便于跨版本对照。"""
    bucket: dict[tuple, dict] = {}
    for e in record["agent_events"]:
        ev = e.get("ev")
        if ev not in DECISION_EVENTS:
            continue
        key = (str(e.get("logical")), int(e.get("attempt", 0)))
        bucket.setdefault(key, {"logical": key[0], "attempt": key[1]})[ev] = e.get("detail")
    return [bucket[k] for k in sorted(bucket)]


def chain_text(stages: list[str]) -> str:
    """把一次发送内的阶段按规范顺序整理成可读链（保留实际出现过的）。"""
    if not stages:
        return "-"
    ordered = [s for s in STAGE_ORDER if s in stages]
    extra = [s for s in stages if s not in STAGE_ORDER]
    return "→".join(ordered + extra)


def main() -> None:
    run_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else _latest_run()
    records = json.loads((run_dir / "records.json").read_text(encoding="utf-8"))
    results = [evaluate(r) for r in records]
    (run_dir / "stage_alignment.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    by_key = {(r["case"], r["version"], r["mode"]): r for r in records}
    L = [f"# 关卡 2 阶段对齐报告（run {run_dir.name}）", ""]

    L.append("## 1. 钩子健康度（版本加载验证）")
    L.append("")
    L.append("| 运行 | 命中 | 缺失 | 结论 |")
    L.append("|---|---|---|---|")
    for r in results:
        h = r["hook_health"]
        L.append(
            f"| {r['run_id']} | {h['applied']} | {len(h['missing'])} | "
            f"{'OK' if h['ok'] else 'MISSING: ' + '; '.join(h['missing'])} |"
        )
    L.append("")

    L.append("## 2. 同一 logical 的两侧计数与因果")
    L.append("")
    L.append("| 运行 | logical | 客户端发送 | 其中到达服务端 | 服务端到达 | 结论 |")
    L.append("|---|---|---|---|---|---|")
    for r in results:
        for lg in r["logicals"]:
            L.append(
                f"| {r['run_id']} | {lg['logical']} | {lg['client_sends']} | "
                f"{len(lg['delivered_sends'])} | {lg['server_requests']} | {lg['verdict']} |"
            )
    L.append("")

    L.append("## 3. 判定取值（同一处判定实际返回了什么）")
    L.append("")
    L.append("| 运行 | logical | 第k次 | 收到的异常 | StreamAllocation 判定 | recover 返回 | followUp 返回 |")
    L.append("|---|---|---|---|---|---|---|")
    for r in results:
        if r["mode"] != "fault":
            continue
        rec = by_key[(r["case"], r["version"], r["mode"])]
        for d in decisions(rec):
            L.append(
                f"| {r['run_id']} | {d['logical']} | {d['attempt']} | "
                f"{_short(d.get('RECOVER_EXCEPTION'))} | {d.get('SA_RECOVER_DECISION', '-')} | "
                f"{d.get('RECOVER_RESULT', '-')} | {d.get('FOLLOWUP_RESULT', '-')} |"
            )
    L.append("")
    L.append("读法：同一案例、同一次发送、拿到的异常类型相同，判定值不同 —— "
             "差异因此可以归到守卫语义上，而不是\"环境不一样\"。\n")

    L.append("## 4. 注入点坐标（服务端实际执行的故障落在哪个阶段）")
    L.append("")
    L.append("| 运行 | logical | 服务端第几次到达 | 执行动作 | 阶段边界 | 客户端发送序号 |")
    L.append("|---|---|---|---|---|---|")
    for r in results:
        if r["mode"] != "fault":
            continue
        for lg in r["logicals"]:
            for m in lg["mapping"]:
                plan = ""
                if 0 < m["server_arrival_index"] <= len(lg["server_plan"]):
                    plan = lg["server_plan"][m["server_arrival_index"] - 1]
                L.append(
                    f"| {r['run_id']} | {lg['logical']} | {m['server_arrival_index']} | "
                    f"{plan} | {m['boundary']} | #{m['client_send_index']} |"
                )
    L.append("")

    L.append("## 5. 跨版本阶段链（故障条件）：同一请求第 k 次发送走到哪些阶段")
    L.append("")
    for case in ("C1", "C2", "C3"):
        L.append(f"### {case}")
        L.append("")
        L.append("| 版本 | logical | 第1次 | 第2次 | 第3次 |")
        L.append("|---|---|---|---|---|")
        for v in ("2.7.5", "3.2.0", "3.3.0"):
            rec = by_key.get((case, v, "fault"))
            if not rec:
                continue
            cli = client_attempts(rec)
            for lg in sorted(cli):
                cells = [chain_text(cli[lg].get(k, [])) for k in (1, 2, 3)]
                L.append(f"| {v} | {lg} | " + " | ".join(cells) + " |")
        L.append("")

    ok = sum(1 for r in results if r["aligned"])
    L.append(f"## 汇总：{ok}/{len(results)} 个运行通过阶段对齐")
    L.append("")
    L.append("对齐成立的含义：在坐标 (logical, attempt, stage) 上两个版本说的是同一件事，"
             "因此故障注入配置可以跨版本复用。它只保证「注入位置可比」，"
             "不保证两版行为相同——行为不同正是要检测的对象。")
    L.append("")
    L.append("client_side_only 表示该 logical 的发送没有到达服务端（连接阶段就失败），"
             "这类故障只能由客户端侧手段制造（如自定义 Dns + 黑洞地址），"
             "服务端型故障注入对它无定义——这正是 C2 与 C1/C3 的区别。")
    (run_dir / "align.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"alignment -> {run_dir / 'align.md'}")
    for r in results:
        if not r["aligned"]:
            print("  NOT ALIGNED:", r["run_id"], r["hook_health"]["missing"],
                  [(l["logical"], l["verdict"]) for l in r["logicals"]])


def _short(name) -> str:
    if not name:
        return "-"
    return str(name).rsplit(".", 1)[-1]


def _latest_run() -> Path:
    runs = sorted(p for p in (HARNESS / "runs").iterdir() if p.is_dir() and p.name[0].isdigit())
    if not runs:
        raise SystemExit("no run dir")
    return runs[-1]


if __name__ == "__main__":
    main()
