# M2 A5 运行态采样与回放复验

**结论**　两组 OkHttp 历史样本都通过了本地复验。过去只在发送时采样，现在还记录进入调用、收到响应和结束读取时的状态。固定 A5 代码和模型，仅把旧快照换成新快照，缺失状态的唯一来源从 162 项降到 104 项。两组原有故障计划均保留，未增加新计划。

[任务清单](../../m2/M2-NEXT-STEPS.md) · [B5 字段清单](b-phase2.md#b5) · [三轮数据](a5-capture.json) · [复验脚本](../../../work/m2/tests/verify_a5.py) · [采样契约](../../m2/M2-CONTRACT.md)

## 1. 实际采到了什么

每组包括旧版和新版。每侧先以 L0 预热，再执行目标请求 L1。正常请求返回 200。每组快照从 **4 条增至 16 条**，字段记录从 52 条增至 148 条。字段记录数包括值为 `UNKNOWN` 的项，也包括在不同请求中重复观察的字段。

| 采样位置 | L1 坐标 | 两个版本各自核实的内容 |
|---|---|---|
| `Call / RealCall.getResponse` | `0 / LIB_CALL` | 尚未发送。参数 0 和 `originalRequest` 在同次运行内指向同一对象。采到 POST、请求体、URL、客户端、取消标志和布尔参数。参数 1 为 false。 |
| `HttpEngine.sendRequest` | `1 / SEND_REQ` | 首次发送。读超时 250 毫秒，记录原请求 URL 的主机、端口和协议。请求可能被重新构造，只核对入口 URL 的对象标识。 |
| `HttpEngine.followUpRequest` | `1 / FOLLOWUP` | 已收到响应。采到响应对象、状态码、请求和连接路由。200 只反映当前运行，不能固定故障响应。 |
| `AbstractSource.endOfInput` | `1 / READ_RESP` | 读取结束。采到外部流对象 `this$0`、状态值 5 和超时对象。按方法声明类取字段，避免读到子类遮蔽的同名字段。 |
| `HttpEngine.sameConnection` | `1 / FOLLOWUP`，独立 408 对照 | 正常 200 未进入此方法。修复组旧版和新版另跑 408，各自记录参数 URL 与原请求 URL，逐项核对 host、port、scheme，随后第 2 次发送得到 200。 |

采样阶段与注入点分别编号。入口的 0 表示尚未发送，故障注入的尝试序号仍从 1 开始。独立 408 的结果只用来验证采样位置和字段来源，未合入正常快照或加入 SAT 统计。正常样本中 `sameConnection` 的 140 条记录仍缺参数，保留诊断。

四个历史 JAR 的字节码显示，`RealConnection.getRoute()` 或 `route()` 直接返回 `route` 字段。仅当快照证实接收者是该类，且该状态仍有效时才按字段读取。其他实现继续按未知调用处理。

## 2. 如何看三轮结果

基线为 [A4 主线 e73d7fa](https://github.com/LuZijie678/recovery-regression/commit/e73d7faebb09e8f5973efdef3038c6c9aac7bc13)。三轮使用相同历史 JAR、M1 分析和预算。每个锚点最多 8 条路径，发送上限 3，调用深度 4，单次求解上限 2 秒，关闭降级枚举。前两轮读取完全相同的 A4 快照，后两轮运行完全相同的 A5 代码和模型。

| 运行条件 | 模型哈希前缀 | 缺失状态来源 | B5 三类唯一缺口 | 单侧 UNKNOWN | 单侧可行 | 无共同注入点 | 联合 SAT | 代表计划命中 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| A4 基线 | `6f9816036352` | 155 | 417 | 1,286 | 51 | 84,781 | 8 | 2/2 |
| A5 使用 A4 快照 | `b6dbd5a72a32` | 162 | 426 | 1,330 | 51 | 92,021 | 8 | 2/2 |
| A5 重新采样 | `b6dbd5a72a32` | 104 | 359 | 1,282 | 51 | 84,362 | 8 | 2/2 |

**为什么补了很多字段，UNKNOWN 只比 A4 少了 4 条？**　一条路径可能有多处缺口。补齐入口参数后，分析会继续遇到尚未建模的方法。A5 的 1,282 条未知记录按首个原因分为参数未绑定 580 条、状态缺失 218 条、未知调用 272 条、正常响应码仅供观察 212 条。最后一类仍记为 UNKNOWN。B5 的唯一缺口只按根方法、原因和来源统计前三类，分别为 64、104、191 项。展开与裁剪也会改变路径条数。

以引入组旧版的两个 B5 示例说明。路径编号只在本批次有效。

| 样例 | 现已绑定 | 仍需判断 |
|---|---|---|
| `old-480-1` | 请求参数、布尔参数、body、client 和 canceled | 节点 2508 的 `Request.Builder` 构造调用 |
| `old-3239-1` | 外部对象、流状态和 timeout | 节点 2760 的 `ForwardingTimeout.delegate()` |

三轮的 51 条可行记录按版本侧、锚点、节点序列、动作和注入点核对一致。快照中有两类预期缺口。每组 4 次发送时连接尚为空，读取子字段 `streamCount` 得到 `UNKNOWN / NULL_PARENT`。每组另有 4 条正常请求未经过 `sameConnection`。引入组的 `endOfInput` 从 `()V` 变为 `(Z)V`，两次请求各有 3 个字段记录来源变化。两侧按自己的签名读取。

## 3. 真实故障回放

在服务端读完 L1 首次请求体后，扣留响应 1,000 毫秒。每个版本对的 4 条 SAT 对应同一计划，选 1 条实测。两组计划键均与 [A4](a4-pairing.json) 一致，双侧故障均激活，服务端计数与 Agent 发送序号吻合。

| 版本对 | 单侧 UNKNOWN，A4 → A5 | A5 代表目标 | 预测与实测 L1 请求总数，旧 → 新 |
|---|---:|---|---|
| 引入 `3b44fa37^ → 3b44fa37` | 776 → 770 | `G20032` | 1 → 2 |
| 修复 `51e4e398^ → 51e4e398` | 510 → 512 | `G35147` | 2 → 1 |

A5 本轮 8 条 SAT 中执行 2 条，剩余 6 条未执行。另有 124 条 UNSAT。此处只报告 OkHttp 本地结果，AB2 的 Apache HttpClient 5 实机验证仍待开展。

## 4. 如何复验

本地使用 JDK 17.0.21.1、Python 3.15.0、Z3 5.5.0。M1 53 项、M2 140 项测试全部通过，无跳过，含 [15 项 A5 专项测试](../../../work/m2/tests/test_a5_capture.py)。按 [B 侧说明](../../../work/m2/B-GUIDE.md#phase2)准备同批历史 JAR、M1 图及依赖。将 `RECOVERY_ASSETS`、`JAVA_HOME` 设为实际绝对路径。下例在 A5 仓库根目录运行，旁边的 `a4-baseline` 目录放置干净的 `e73d7fa` 源码。两个目录分别构建 Agent。

```powershell
$base = (Resolve-Path 'work/m1/out/b-history').Path
$out = Join-Path (Get-Location).Path 'work/m2/out/a5'
Push-Location ../a4-baseline
pwsh -NoProfile -File tools/m1.ps1 -Action Build
python work/harness/python/build.py
python work/m2/tests/verify_b_phase2.py --base $base --out "$out/before"
Pop-Location

pwsh -NoProfile -File tools/m1.ps1 -Action Build
python work/harness/python/build.py
python -m unittest discover -s work/m1 -p 'test_*.py' -v
python -m unittest discover -s work/m2/tests -p 'test_*.py' -v
python work/m2/tests/verify_b_phase2.py --base $base --snapshots "$out/before" --out "$out/control"
python work/m2/tests/verify_b_phase2.py --base $base --out "$out/after"
python work/m2/tests/verify_a5.py --base $base --before "$out/before" --control "$out/control" --after "$out/after" --probe-out "$out/probe408" --out "$out/a5-capture.json"
```

最后一条命令应输出 `A5 passed`。动态端口与单次运行内的对象编号可能改变，脚本核对每一批自己的输入摘要。联合复核时可优先检查两条遗留调用及 408 对照。
