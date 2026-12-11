# -*- coding: utf-8 -*-
"""M2 路径条件构造与联合求解的最小可跑示例（v2）。

这是教学用简化模型：只抽取 OkHttp #2394 涉及的判定结构（2.7.5 / 3.2.0 / 3.3.0），
不等价于真实源码，不能当作事实依据引用。真实源码位置见 ACCEPTANCE-step1-2.md §1.3。

与 v1 的差别（v1 的 pc0 方向写反、且把"路径条件"与"动作结果"混成一个布尔量，见下列各段注释）：

  1. 故障分成两个阶段：连接阶段超时（黑洞地址）与发送后读超时（扣留响应）。
     #2394 的回归只发生在第二个阶段，v1 把两者混在一起，所以说不清。
  2. 每一版算的是"路径条件"，另有独立的 outcome 变量表示"调用方看到什么"。
     DifferentObservedBehavior 写成 outcome0 != outcome1，而不是让 PC 自己充当结果。
  3. 守卫的编码方向对着源码写：2.7.5 在 IOException 路径上对 InterruptedIOException 直接返回不可恢复，
     所以发送后读超时一律不重发；3.2.0 把它改成"是 SocketTimeoutException 就恢复"；
     3.3.0 补上 routeException 参数，要求"超时且发生在连接阶段"。

脚本末尾带自检：每组查询的期望 sat/unsat 与实际不符会直接报错。
"""
from z3 import And, Bool, Implies, Int, Not, Solver, sat, unsat

# ---------------------------------------------------------------------------
# 变量
# ---------------------------------------------------------------------------
# u：客户端可控制的配置（应用能设的读超时）
u = Int('read_timeout_ms')
# F：故障配置。withhold=True 表示服务端扣留响应；False 表示连到黑洞地址（连接阶段就不通）
withhold = Bool('fault_withhold_response')
fault_delay = Int('fault_delay_ms')     # 扣留时长，只有 withhold 时才用得上
fault_once = Bool('fault_once')         # True=故障只激活一次；False=每次尝试都激活

# s：切片相关的前置状态（同一前置操作产生，两版共用——这就是"状态链接"）
routes = Bool('state_more_routes')      # 是否还有可尝试的路由
body_buf = Bool('state_body_buffered')  # 请求体是否可重放（RetryableSink）
reused = Bool('state_reused_conn')      # 连接是否来自连接池（streamCount >= 2）

# 每版各自经历的超时阶段（SameInjectionPoint 要求两者相同）
after0 = Bool('after_send0')
after1 = Bool('after_send1')

# 可观测结果：True = 重发并拿到响应；False = 异常抛给调用方
out0 = Bool('outcome0')
out1 = Bool('outcome1')


# ---------------------------------------------------------------------------
# 三个版本的"可恢复判定"（路径条件），逐条对着源码写
# ---------------------------------------------------------------------------
def path_275(after_send):
    """2.7.5：StreamAllocation.recover(IOException, Sink)。

    isRecoverable(IOException) 对 InterruptedIOException 直接 return false（行 358），
    所以发送后读超时一律不重发；连接阶段走 RouteException 分支，SocketTimeoutException 可换路由。
    另有 streamCount == 1 守卫（行 334）：非复用连接不重试。
    """
    is_recoverable = Not(after_send)
    new_conn_guard = Implies(after_send, reused)
    retryable_body = Implies(after_send, body_buf)   # 连接阶段 requestBodyOut 为 null，恒可重放
    # 注意：发送后读超时这一支上，routes / retryable_body / new_conn_guard 都是死合取项——
    # is_recoverable 先一步为假，后面三条根本没机会否决。保留它们是为了看出"谁在起决定作用"。
    return And(is_recoverable, routes, retryable_body, new_conn_guard)


def path_320(after_send):
    """3.2.0：isRecoverable 改成 `return e instanceof SocketTimeoutException`（行 336），
    streamCount 守卫被删除，于是发送后读超时也重发。"""
    return And(routes, Implies(after_send, body_buf))


def path_330(after_send):
    """3.3.0：isRecoverable(e, routeException) = SocketTimeoutException && routeException（行 398），
    即只有"连接阶段的超时"可恢复，发送后读超时不可恢复。"""
    return And(Not(after_send), routes, Implies(after_send, body_buf))


# ---------------------------------------------------------------------------
# 联合求解的约束集
# ---------------------------------------------------------------------------
def constraints(path0, path1, link_stage=True, timing=True, scenario=None):
    """path0/path1 是两版的路径条件表达式。

    scenario=True 固定为"扣留响应"（超时发生在发送后）；False 固定为"黑洞地址"（连接阶段超时）；
    None 不固定阶段。固定阶段是查询的前提，不是结论——不固定的话求解器会自己挑一个最容易出现差异的场景。
    """
    cons = [
        # 可观测结果由路径条件决定；扣留型故障只有在"只激活一次"时才可能被另一次尝试绕开
        out0 == And(path0, Implies(after0, fault_once)),
        out1 == And(path1, Implies(after1, fault_once)),
        u > 0, fault_delay > 0,
    ]
    if scenario is not None:
        cons.append(withhold == scenario)
    if link_stage:
        # SameInjectionPoint：故障配置只有一个，两版必然处在同一阶段
        cons += [after0 == withhold, after1 == withhold]
    if timing:
        # R：超时必须落在应用合法区间；扣留必须真的长于读超时，否则根本不会超时
        cons += [
            u >= 100, u <= 60000,
            Implies(withhold, And(fault_delay > u, fault_delay <= 600000)),
        ]
    return cons


def run(tag, cons, extra=None, expect=None):
    s = Solver()
    s.add(cons)
    if extra is not None:
        s.add(extra)
    r = s.check()
    mark = "" if expect is None else ("  ✓" if r == expect else f"  ✗ 期望 {expect}，实得 {r}")
    print(f"[{tag}] -> {r}{mark}")
    if r == sat:
        m = s.model()
        pairs = sorted((str(d), str(m[d])) for d in m.decls())
        print("    " + ", ".join(f"{k}={v}" for k, v in pairs))
        # 物理可实现性自检：两版所处的阶段必须与故障配置一致
        d = dict(pairs)
        bad = [k for k in ('after_send0', 'after_send1')
               if k in d and 'fault_withhold_response' in d
               and d[k] != d['fault_withhold_response']]
        if bad:
            stage = {"True": "发送后读超时", "False": "连接阶段超时"}
            f = d.get('fault_withhold_response', '?')
            print(f"    ^ 该解不可复现：故障配置是{stage.get(f, '?')}，"
                  f"但模型给旧版安排的是{stage.get(d.get('after_send0', '?'), '?')}、"
                  f"新版是{stage.get(d.get('after_send1', '?'), '?')}。"
                  "两版的阶段必须由同一个故障配置决定，这里被拆开了——"
                  "只有不施加 SameInjectionPoint 时才会出现。")
    print()
    return r, s


print("=" * 78)
print("A. 场景一：连接阶段超时（黑洞地址）—— 对应 #1736，是\"不该报回归\"的对照")
print("=" * 78)
A = constraints(path_275(after0), path_320(after1), scenario=False)
run("A 2.7.5 vs 3.2.0，连接阶段超时，问\"两版结果不同吗\"", A,
    extra=(out0 != out1), expect=unsat)
print("   读法：两版都按 hasMoreRoutes 走，有没有可换路由是同一个状态，所以结果必然相同。\n")

print("=" * 78)
print("B. 场景二：请求已发出后读超时（扣留响应）—— 对应 #2394")
print("=" * 78)
B = constraints(path_275(after0), path_320(after1), scenario=True)
run("B 2.7.5 vs 3.2.0，发送后读超时，问\"两版结果不同吗\"", B,
    extra=(out0 != out1), expect=sat)
print("   读法：旧版把异常抛给调用方，新版重发拿到响应。这就是回归候选。")
print("   state_more_routes=True 与实测一致：C1 里 3.2.0 在单条地址上也重发了，")
print("   说明当时 routeSelector.hasNext() 为真，不是模型为了凑出差异硬塞的条件。\n")

B2 = constraints(path_275(after0), path_320(after1), scenario=True)
run("B2 同上，但故障在每次尝试都激活（fault_once=False）", B2,
    extra=And(out0 != out1, Not(fault_once)), expect=unsat)
print("   读法：重发又一次被扣留，最后仍然是抛异常，两版结果反而一样。")
print("   结论：这个回归只在\"故障只激活一次\"时可见——故障参数会改变可满足性。\n")

print("=" * 78)
print("C. 场景二：3.2.0 vs 3.3.0 —— 有差异，但方向是修复")
print("=" * 78)
C = constraints(path_320(after0), path_330(after1), scenario=True)
run("C 3.2.0 vs 3.3.0，发送后读超时，问\"两版结果不同吗\"", C,
    extra=(out0 != out1), expect=sat)
print("   读法：差异存在，但旧的是重发、新的改为抛异常（3.3.0 补回 routeException）。")
print("   \"有差异\" 不等于 \"是回归\"，方向要用契约判据判断。\n")

print("=" * 78)
print("D. 撤掉 SameInjectionPoint：允许两版处在不同阶段")
print("=" * 78)
D_unlinked = constraints(path_275(after0), path_330(after1), link_stage=False, scenario=False)
run("D1 2.7.5 vs 3.3.0，不约束同阶段，问\"两版结果不同吗\"", D_unlinked,
    extra=(out0 != out1), expect=sat)
D_linked = constraints(path_275(after0), path_330(after1), link_stage=True, scenario=False)
run("D2 同一对版本，约束同阶段", D_linked, extra=(out0 != out1), expect=unsat)
print("   读法：D1 的 sat 是假差异——求解器把两版安排在了**不同的故障阶段**（具体哪一版在哪一边"
      "由它自己挑，两组结果都可能出现），而现实中故障配置只有一个。加上 SameInjectionPoint 后变 unsat。\n")

print("=" * 78)
print("E. 去掉 R（时序约束）：解退化成物理上造不出来的配置")
print("=" * 78)
E = constraints(path_275(after0), path_320(after1), timing=False, scenario=True)
run("E 2.7.5 vs 3.2.0，只留代码层约束，问\"两版结果不同吗\"", E,
    extra=(out0 != out1), expect=sat)
print("   读法：仍然 sat，但 read_timeout_ms 会退化到 1ms 量级——")
print("   没有任何东西保证\"超时是应用会设的值、扣留时长服务端可控\"。")
print("   所以 R 在这份模型里改变的是解的可信度，不是可满足性；改变可满足性的是故障参数（见 B2）。\n")

print("=" * 78)
print("F. 反向要求：旧版在发送后读超时也重发")
print("=" * 78)
F = constraints(path_275(after0), path_320(after1), scenario=True)
run("F 在 B 的基础上要求 outcome0 也成立", F,
    extra=And(out0 != out1, out0), expect=unsat)
print("   读法：unsat 来自 2.7.5 的 isRecoverable 守卫（发送后一律不可恢复），")
print("   不是公式里同时写了 x 与 ¬x——去掉这条要求就是 B 的 sat。\n")

print("=" * 78)
print("G. 反向自检：上面几个 unsat 是\"两版结果相同\"，不是\"整个公式不可满足\"")
print("=" * 78)
for name, cons in (("A 的约束（去掉\"结果不同\"）", A),
                   ("B2 的约束（去掉\"结果不同\"）", B2),
                   ("D2 的约束（去掉\"结果不同\"）", D_linked),
                   ("F 的约束（去掉\"旧版也重发\"）", F)):
    s2 = Solver()
    s2.add(cons)
    print(f"  {name} -> {s2.check()}")
print("   四个都应是 sat：说明该场景本身可成立，unsat 只来自那一条额外要求。\n")

print("=" * 78)
print("H. 与实测对照（harness 跑了真实 jar，run 20261127-184738）")
print("=" * 78)
print("  模型断言                                harness 实测")
print("  连接阶段超时：两版都换路由，无差异   ->  C2：2.7.5 / 3.2.0 / 3.3.0 全部 PASS")
print("  发送后读超时：2.7.5 抛异常            ->  C1：2.7.5 PASS（抛 InterruptedIOException）")
print("  发送后读超时：3.2.0 重发              ->  C1：3.2.0 FAIL（服务端收到同一 body 两次）")
print("  发送后读超时：3.3.0 抛异常            ->  C1：3.3.0 PASS")
print("  两侧独立，结论一致，说明模型没有为了\"好看\"而拼凑。\n")

print("=" * 78)
print("主查询的 SMT-LIB 形式（真正喂给求解器的断言）")
print("=" * 78)
s = Solver()
s.add(B)
s.add(out0 != out1)
print(s.sexpr())

# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------
EXPECTED = [
    ("A  连接阶段超时，无差异", A, (out0 != out1), unsat),
    ("B  发送后读超时，有差异", B, (out0 != out1), sat),
    ("B2 故障每次激活，差异消失", B2, And(out0 != out1, Not(fault_once)), unsat),
    ("C  3.2.0→3.3.0，差异存在但方向是修复", C, (out0 != out1), sat),
    ("D1 不约束同阶段，出现假差异", D_unlinked, (out0 != out1), sat),
    ("D2 约束同阶段，假差异消失", D_linked, (out0 != out1), unsat),
    ("E  去掉 R，仍 sat 但解退化", E, (out0 != out1), sat),
    ("F  要求旧版也重发，不可满足", F, And(out0 != out1, out0), unsat),
]
failed = []
for name, cons, extra, want in EXPECTED:
    s = Solver()
    s.add(cons)
    s.add(extra)
    got = s.check()
    if got != want:
        failed.append(f"{name}: 期望 {want}，实得 {got}")

print("\n自检：", "全部通过（%d/%d）" % (len(EXPECTED) - len(failed), len(EXPECTED))
      if not failed else "失败 -> " + "; ".join(failed))
if failed:
    raise SystemExit(1)
