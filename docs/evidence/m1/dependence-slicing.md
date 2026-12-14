# M1 B 历史验收记录

2026-12-01 完成两组 [A+B 联合复验](#ab-联合复验)。2026-12-05 修正导入重排与形参定位。2026-12-06 增加条件候选筛选（`IF_HEADER_EXCLUDES_HANDLER`）与分起点守卫（`guard_analysis_version: 1`）。2026-12-08 补齐 `DEPTH_CUTOFF_SUMMARY`、确定性键序与修复提交专用 `okhttp-3.3.0-early.hooks`。2026-12-12 在合入 M1 第 1–6 项增强（`guard_details`、种子定位补齐、`LambdaMetafactory` 跨 Lambda 建边、同 JAR 按需扩展 `owners`、匿名类/局部类 JVM 二进制名解析及 JAR 交叉校验、无 hook 启发式阶段识别）后，使用 `run_b_history.ps1 -Pair both -Offline -Archive` 与 `audit_statement_evidence.py` 刷新了两组归档、[statement-evidence.json](statement-evidence.json) 和 [history-statistics.json](history-statistics.json)。

当前归档在 Windows 上使用 `javac 21.0.13.1`（`--release 8 -g -proc:none`）、Soot 4.5.0 和 Okio 1.6.0 从上游 Git 对象构建。分析调用深度为 1，四侧实际均到达 1。运行步骤见[代码导读](../../../work/m1/B-GUIDE.md)。

| 历史样本 | A 变更数 | A 语句对应数 | 旧 / 新方法图 | 旧 / 新受影响锚点 | 旧 / 新 CFG 处理器异常边 | 完整输出 |
|---|---:|---:|---:|---:|---:|---|
| 引入 | 169 | 3,935 | 377 / 372 | 524 / 501 | 768 / 775 | [program_analysis.json.gz](b-history/introduce/program_analysis.json.gz) |
| 修复 | 30 | 1,787 | 270 / 270 | 264 / 264 | 566 / 566 | [program_analysis.json.gz](b-history/fix/program_analysis.json.gz) |

两组总状态均为 `PARTIAL`。锚点数按每侧唯一编号统计，包含调用、显式逸出 throw 或方法异常出口。两个版本即使数量相等，调用目标、守卫或依赖证据也可能不同。处理器异常边按 `cfg_edges` 中的 `EXCEPTION` 统计，逸出方法的 `ESCAPE` 另行存放。

## 工件溯源

| 样本与侧 | 完整上游提交 | 本次 JAR 的 SHA-256（2026-12-12 `javac 21.0.13.1 --release 8`） |
|---|---|---|
| 引入旧 | `00c9db7859ed4edac380b25c3be61afd9ece0e5d` | `a3836dba0f4c044998ec9464fa66499958cf8fee63ff677fecfeac4ad51ae2f2` |
| 引入新 | `3b44fa37675c1d68298283ae4b8b45cd5771888d` | `17166f493c85496ad019af72b59d65556d4675230625590c1471039f70b76778` |
| 修复旧 | `c9ad163e92fe252f23b743d694f68967a29eae7c` | `5719ff889cdca42cf4ccc28bc696c3e84a3fb628a0da62d307a95fb6bc1bd366` |
| 修复新 | `51e4e39842596ece3d0d2c327911a7702607cb3e` | `3bde90be0bfefd00941bccae32a3a2796dbab22a0fea16e1425fd5af89d791de` |

两组归档的 JAR 哈希与 [A 的 Windows 构建记录](diff-mapping.md)一致。每侧用同批次的 JAR、构建清单、A 的 `change_set` 与 B 实测哈希核对工件溯源。

## 四处源码对照

| 样本与侧 | 切片锚点 | 同一方法内保留下来的未改重试开关 |
|---|---|---|
| 引入旧 | `HttpEngine.recover(IOException,Sink)` 第 379 行的 `close()` | 第 375 行 `client.getRetryOnConnectionFailure()` |
| 引入新 | 同重载第 357 行的 `close()` | 第 353 行的同一开关 |
| 修复旧 | `HttpEngine.recover(IOException,Sink)` 第 361 行的 `close()` | 第 357 行 `client.retryOnConnectionFailure()` |
| 修复新 | `HttpEngine.recover(IOException,boolean,Sink)` 第 361 行的 `close()` | 第 357 行的同一开关 |

修复新版可复查 `c28`。在 A 给出的第 319 行多个 Jimple 候选中，有一个条件能影响 `StreamAllocation.recover` 的返回。该返回沿匹配调用点进入 `HttpEngine.recover`，影响第 353 行的判断；第 357 行外层重试开关又控制第 361 行 `close()`。示例前向证据经过外部 getter 的 `UNKNOWN_CALL_SUMMARY`。后向切片列出该 getter 调用和条件跳转，外部方法体仍有解析范围限制。

引入组两侧使用 `okhttp-3.2.0-early.hooks`。原 3.2.0 表按 `RealCall.execute` 匹配，而这些提交上的入口类仍为 `okhttp3.Call`，`LIB_CALL` 因此落空；换表后该条在两侧均匹配 `Call.execute()Lokhttp3/Response;`，其余十条规则也均为 `STATIC_MATCH`。修复组旧侧使用 `okhttp-3.2.0.hooks`，新侧使用对应提交 `51e4e398` 的 `okhttp-3.3.0-early.hooks`（该提交仍保留 `StreamAllocation#recover(Ljava/io/IOException;ZLokio/Sink;)Z`，与正式版 3.3.0 移除该方法的重构不同），两侧 11 条规则均达到 `STATIC_MATCH`，`close()` 切片均关联 `RECOVER`、`RECOVER_EXCEPTION` 与 `SA_RECOVER_DECISION`。阶段不可对应（`NO_CORRESPONDENCE`）分支继续由受控测试及未关联锚点的诊断覆盖。

## 怎样读 PARTIAL

- 按 JAR 构建输入统计生产代码变更位置，引入组旧侧定位 80/88、新侧 58/64，修复组旧侧 8/8、新侧 12/12。分母为该侧适用的生产 `CODE` 变更。取得至少一个 Jimple 候选计为定位。另有测试变更侧引入组旧 9、新 35，修复组旧 0、新 11。
- 引入组移除了 10 条内容相同的导入重排记录。引入组 1 处、修复组 4 处新增形参只在新侧计入，并按方法描述符和 JVM 参数序号取得 `@parameter` 节点。
- 引入组旧侧另有 7 条方法入口证据、1 条字段读写证据。新侧另有 2 条方法入口、2 条字段读写和 2 条局部变量定义证据。两条局部变量记录均来自 `StreamAllocation.findConnection` 第 142 行的 `selectedRoute` 声明，并引用第 160、164 行对同一个 Jimple 局部变量的赋值。引入组旧侧 88/88、新侧 64/64 个生产变更侧具有切片种子。
- 生产语句对采用“全量 AST → 可执行语句 → Jimple 可直连语句”三层口径统计（2026-12-12 归档，含匿名类与局部类映射）：
  - **全量 AST 生产语句对**：双侧候选命中为引入组 `1165/1216`（95.8%）、修复组 `769/808`（95.2%）；两侧各有一个候选的分别为 290、223 对，至少一侧有多个候选的分别为 875、546 对。
  - **可执行生产语句对**：拆出由 A 按 JDT AST 标注并经 `javap` 反查确认的无独立指令结构头（`STRUCTURAL_ONLY`，引入组 46 对、修复组 36 对，含 `try {`、`case/default:`、未初始化局部声明与 `do / while (true)`）后，命中率为引入组 `1165/1170`（99.6%）、修复组 `769/772`（99.6%）。
  - **Jimple 可直连生产语句对**：再依据 [statement-evidence.json](statement-evidence.json) 的同源 JAR 字节码审计拆出编译器/IR 转换导致无独立 Jimple 单元的项（引入组 3 对 Soot 布尔常量折叠 + 2 对 `finally` 内联 `continue;`；修复组 1 对 Soot 布尔常量折叠 + 2 对 `finally` 内联 `continue;`）后，**命中率为引入组 `1165/1165`（100.0%）、修复组 `769/769`（100.0%），未知漏配 `unexplained_unlocated = 0`**。测试语句对分别为 2,719、979 条。见[统计数据](history-statistics.json)与历史复现日志 [repro-20261208.log](repro-20261208.log)。
- JAR 只包含三个主代码模块。源代码变更中的测试类等没有同侧字节码。引入组每侧各有 8 个请求类未进入 JAR，修复组每侧各有 2 个。相关类、未映射的位置和所属变更保留在报告中。
- 默认只展开所选类中的具体方法。外部 getter、开放虚分派、未解析调用、堆传播范围及深度截断均有诊断。实际取得的四侧方法图中，本次未出现 `GRAPH_UNAVAILABLE`。上述范围约束仍会扩大或缩小静态候选集合。
- 每份归档均保留可解释的空结果语义。受控用例中，Git 提交与工件一致、所有变更均已定位的纯计算方法可得到 `OK` 和空的 `affected_calls`。在行号缺失的用例中则为 `PARTIAL`，两侧 JAR 均对调时为 `FAILED`。

## 跨行漏配和多候选抽查

用两侧 JAR 的 `javap -c -l -p`、Git 源码和归档 Jimple 核查了原先有字节码行号证据的九对语句。五对调用符合 AST 范围、完整调用签名和类文件行号约束，已补充 `BYTECODE_INVOCATION` 证据。

| 样本 | 操作 | 旧侧字节码行 → Jimple 行 | 新侧字节码行 → Jimple 行 |
|---|---|---|---|
| 引入 | `HttpURLConnectionImpl.getHeaders` 中的 `Headers.newBuilder` | 157 → 158 | 157 → 158 |
| 引入 | `WebSocketCall` 构造器中的 `Request.newBuilder` | 73 → 74 | 73 → 74 |
| 引入 | `HttpEngine.readNetworkResponse` 中的 `Response.newBuilder` | 748 → 749 | 726 → 727 |
| 修复 | `HttpURLConnectionImpl.getHeaders` 中的 `Headers.newBuilder` | 165 → 166 | 165 → 166 |
| 修复 | `HttpEngine.readNetworkResponse` 中的 `Response.newBuilder` | 734 → 735 | 734 → 735 |

其余四对在两侧均编译成布尔常量压栈和局部槽存储。补充核验沿字节码控制流追踪到同一个局部槽的后续读取，遇到槽被覆盖或退出变量作用域时停止。依据布尔值、条件指令以及跳转和直落目标的源码行，四对均在两侧取得唯一的对应 Jimple 条件使用点。这些记录仍缺少独立赋值单元，语句对命中率继续按原口径计算。

| 样本和赋值位置 | 局部槽 | 两侧 Jimple 使用行 | 核对到的条件 |
|---|---:|---:|---|
| 引入 `Call.getResponse` 288 | 5 | 315 | `0 == 0` |
| 引入 `RealConnection.connectTls` 173 | 6 | 223 | `0 != 0` |
| 引入 `RealConnection.connectTls` 215 | 6 | 223 | `1 != 0` |
| 修复 `RealCall.getResponse` 242 | 5 | 269 | `0 == 0` |

其余 81 对均完成双侧核查。77 对取得结构证据，包括 34 对 `try` 的异常表及 Jimple trap 候选、22 对 `case/default` 的跳转目标、10 对循环的回边、11 对局部声明的槽及存储。另有 4 对 `continue` 找到了所属循环和回边，具体哪条边由该源码语句产生仍缺少可确认的证据。

按调用、守卫、返回和异常四类，每组抽查 8 对。上轮发现的两处 `if (canceled)` 分别位于引入组 `Call.getResponse` 第 279 行、修复组 `RealCall.getResponse` 第 233 行。四侧的原始列表各有 5 个单元，筛选后各保留 3 个，两个异常捕获入口均可从原始列表和异常表回查。重试开关的读字段、getter 和跳转仍保留。按语句对计，引入组共 8 对、修复组共 4 对在双侧应用了筛选。这两组历史输入没有代码变更种子触发筛选，种子筛选另由 B 测试覆盖。逐侧抽查见 [statement-evidence.json](statement-evidence.json)。

抽查了下表五对多候选语句。各候选对应同一源码操作的组成指令，表中结论限于这五对。

| 样本和源码位置（旧 → 新） | 核对到的 Jimple 操作 |
|---|---|
| 引入 `HttpEngine.recover` 375 → 353 | 读取 client、调用重试开关、按返回值跳转 |
| 引入 `StreamAllocation.findConnection` 141 → 143 | 读取锁对象、复制局部变量、进入监视器 |
| 引入 `StreamAllocation.isRecoverable` 349 → 326 | 旧侧返回常量，新侧执行类型判断并返回 |
| 修复 `HttpEngine.recover` 353 → 353 | 读取接收者、调用 `recover`、按返回值跳转，调用签名反映新增布尔参数 |
| 修复 `StreamAllocation.isRecoverable` 336 → 336 | 新侧类型判断后增加对布尔参数的短路判断，再返回结果 |

## c28 调用守卫与分析范围对照

在同批修复组的 JAR、A 产物和 hook 表上，只调整额外分析类与深度。下表均指新侧 `HttpEngine.recover` 第 361 行同一个 `close()`。

| 额外分析类 | 深度 | 完整切片节点 | 守卫数 | 新侧方法图 | 重试 getter 方法体的返回能否在切片中核对 |
|---|---:|---:|---:|---:|---|
| 无 | 1 | 157 | 21 | 123 | 方法体未展开 |
| `okhttp3.OkHttpClient` | 1 | 162 | 21 | 157 | 可以，第 302 行 |
| `okhttp3.OkHttpClient` | 2 | 1003 | 97 | 157 | 可以，第 302 行 |

三组都保留第 357 行的直接守卫。接入 `DEPTH_CUTOFF_SUMMARY` 后的 2026-12-08 默认归档（无额外分析类、深度 1）下，`close()` 完整切片为 225 节点、24 个守卫，调用点侧有 21 个守卫，结果侧有 24 个，两侧共有 21 个，结果侧独有的三个判断仍为 `close()` 内部第 418、421、425 行（上表保留 2026-12-06 同批对照实验记录）。扩大范围后 getter 的显式返回边进入切片，开放虚分派的摘要仍保留，`c28` 展示的一条前向见证仍经过该摘要。

如需复现，先用 `work/m1/run_b_history.ps1 -Pair fix` 生成输入，再从仓库根执行如下 PowerShell 命令。默认结果位于同一输入目录，两个实验报告各写入独立文件。

```powershell
$dir = 'work/m1/out/b-history/fix'
$assets = if ($env:RECOVERY_ASSETS) { $env:RECOVERY_ASSETS } else { '.assets' }
$okio = Join-Path $assets 'work/jars/okio-1.6.0.jar'
foreach ($depth in 1, 2) {
    python work/m1/analyze_changes.py --change-set "$dir/change_set.json" `
      --old-jar "$dir/old.jar" --new-jar "$dir/new.jar" `
      --old-classpath $okio --new-classpath $okio `
      --old-hooks work/harness/hooks/okhttp-3.2.0.hooks --new-hooks work/harness/hooks/okhttp-3.3.0.hooks `
      --old-owner okhttp3.OkHttpClient --new-owner okhttp3.OkHttpClient `
      --depth $depth --output "$dir/owner-depth-$depth.json.gz"
}
```

## 验证与复核

从仓库根目录运行：

```powershell
python work/m1/verify_b_evidence.py --statement-evidence docs/evidence/m1/statement-evidence.json --statistics-output docs/evidence/m1/history-statistics.json
python work/m1/review_anchor.py docs/evidence/m1/b-history/fix/program_analysis.json.gz --side new --exact-method 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;ZLokio/Sink;)Lokhttp3/internal/http/HttpEngine;' --line 361 --change c28
```

重建后的 JAR 位于 `work/m1/out/b-history` 时，可复跑补充核验。

```powershell
python work/m1/audit_statement_evidence.py --history .assets/work/upstream/okhttp-git `
  --artifacts work/m1/out/b-history --output docs/evidence/m1/statement-evidence.json
```

第一条命令对两组四侧进行检查，包括提交及声明哈希关联、图引用、每条前向证据的起点和终点、边连续性、调用返回配对、守卫的切片归属、hook 引用与四处指定的源码守卫。第二条命令把单个锚点的证据展开为带源码行的语句。需要独立重建时运行 `work/m1/run_b_history.ps1`，再将 `--root work/m1/out/b-history` 传给验证脚本。

2026-12-09 在同一套工具中实测通过 A 的 15 项和 B 的 17 项测试共 32 项。A 补充覆盖 `declaration_targets` 字节级确定性序列化与 `STRUCTURAL_ONLY` 结构头判定；B 覆盖 A 的手写样例与重载、条件头候选筛选与变更种子、分端口调用守卫、三层口径语句统计与字节码证据交叉校验、同一源码行多个候选、完整溯源下的空结果、错 JAR、不含行号、注释过滤、实际跨调用返回、受控外层守卫、异常处理、字段写入到被调用方法、深度截断（含 `DEPTH_CUTOFF_SUMMARY` 保留直接调用点与守卫及过早摘要拒绝校验）、变更侧多行调用字节码补齐、调用点匹配，以及阶段可对应和不可对应两类。另已用 Soot 原型读取发布版 3.2.0 的 `StreamAllocation.isRecoverable` 作为基线。

## 交叉审核记录

依据 [M1 计划](../../m1/M1-PLAN.md#合并到-main-的条件)，A 与 B 需对同一份版本化归档独立核验并签字。本轮审核针对 2026-12-08 归档（复现日志见 [repro-20261208.log](repro-20261208.log)）：

| 角色 | 审核日期 | 核验范围与结论 | 签字状态 |
|---|---|---|---|
| A | 2026-12-08 | 已核验两组四侧 Git 父提交、完整 SHA、JAR 哈希、源码变更与语句对应（含确定性序列化、变更侧跨行调用补齐与 `STRUCTURAL_ONLY` 双口径统计反查）、B 侧 12-06 合入的 `IF_HEADER_EXCLUDES_HANDLER` 与分端口守卫兼容验证、无本机绝对路径残留及 30/30 自动化测试与全量归档验证。本轮由 A 同时代修了 B 侧缺陷（`DEPTH_CUTOFF_SUMMARY` 截断连通性、`okhttp-3.3.0-early.hooks` 阶段匹配）并更新了契约草案，相关自检均通过；B 侧改动与契约修订须待 B 独立评审签字后定稿。结论：A 侧复核与本轮自检通过。 | **A 已签字确认（2026-12-08）** |
| B | 2026-12-08 | 已对 `a63f4c3` 的引入组和修复组归档完成独立技术复核。四侧共 1,458 个受影响锚点、6,441 条变更到锚点的关联与归档一致，四侧均保留直接控制 `close()` 的未改动重试守卫。已复核深度截断、修复提交专用 hook 和变更侧跨行调用定位。两组静态报告均为 `PARTIAL`。发现的前向证据校验漏项已在交付补丁中修正，该基线下本次运行的 8 项 B 侧测试通过。 | **B 已签字确认（2026-12-08）** |
| B（补充审核） | 2026-12-09 | 已独立复核 `cf2e4ce` 三层统计，32/32 测试通过。逐项核对两组分母、未解释漏配与非直连语句证据。[记录及运行日志](b-review-20261209/README.md) | **B 已签字确认（2026-12-09）** |
| A（补充审核） | 2026-12-12 | 针对合入 M1 第 1–6 项增强后刷新的两组归档（`bb71749` / `9b26c4f` 基线）完成复核：53/53 自动化测试全绿；`verify_b_evidence.py` 与 `statement-evidence.json` 核验通过；四侧共 **1,553** 个受影响锚点（`introduce` 524/501、`fix` 264/264）、**7,089** 条变更到锚点关联，孤立 `CALL_OUTCOME = 0`，全部 1,553 个锚点的 `guard_details` 与 CFG `branches` 100% 一致；四侧均通过 `expanded_owners` 展开 8 个同 JAR 关联类并保留未改外层重试守卫与 8 条捕获异常边；完成下述 §4.6 三类资源释放行为专项核验。待 B 侧复核签字后正式冻结 M1。 | **A 已签字确认（2026-12-12）；待 B 签字后冻结** |
| B（补充审核） | 2026-12-13 | 基于 `9bd56cd`，53/53 项测试及两组历史归档验证通过。独立复算四侧 1,553 个锚点、7,089 条变更关联与 44 项 hook 匹配。按归档清单从源码重跑 42 对，除耗时外逐对汇总均与 12 月 12 日记录一致，235,886 个锚点中孤立 `CALL_OUTCOME` 为 0。三对开关对照新增 242 处可解析调用。复核结论限于结果复现与结构检查，42 对均为 `PARTIAL`。Lambda 实际调用边仅在受控测试中验证，跨库样本命中 0 处。通用 `RETRY` 候选存在资源清理和缓存遍历误报。[复核记录](b-review-20261213/README.md) | **B 已签字确认（2026-12-13）** |

### 资源释放三类行为核验（算法方案 §4.6）

对照 [算法方案 v4 §4.6](../../ALGORITHM-IMPLEMENTATION-v4.md#46-验收) “资源释放须区分关闭 socket、归还连接池与丢弃连接”的要求，逐锚点核查 2026-12-12 归档报告：

| 资源释放类别 | 归档中独立定位的调用签名与位置 | 区分依据与守卫边界 |
|---|---|---|
| **关闭 Socket** | `introduce` 旧/新侧：`StreamAllocation#deallocate(ZZZ)V`（L246 / L250）与 `RealConnection#connect`（L110–111 / L111–112）中的 `Util#closeQuietly(Ljava/net/Socket;)V`（旧/新侧各 6 个受影响锚点） | `deallocate` 中 `getSocket()` / `closeQuietly(Socket)` 直接受 L245 / L249 `if toClose == null goto return` 的 `FALSE` 分支控制（仅在连接被移出池后才关闭底层 Socket）；`fix` 组中 `deallocate` L260 在图内但距改动点超过深度 1，由 `DEPTH_LIMIT` 显式标出而非误判无风险。 |
| **归还连接池** | `introduce`（17 个锚点）与 `fix`（15 个锚点）：`HttpEngine#releaseStreamAllocation()V`、`StreamAllocation#release()V` 及 `StreamAllocation#deallocate(ZZZ)V` L231/L238 `release(RealConnection)` 与 L237/L241 `connectionBecameIdle` | 正常释放路径调用 `release() → deallocate(false, true, false)`，保留 `noNewStreams = false` 且 `connectionBecameIdle` 返回 `false` 时留在连接池，与 `closeQuietly(Socket)` 及 `connectionFailed` 路径在调用锚点、参数和守卫切片上完全分离。 |
| **丢弃连接** | `introduce`（6 个锚点）与 `fix`（2 个锚点）：`StreamAllocation#noNewStreams()V`（`Http1xStream$AbstractSource#unexpectedEndOfInput` L371）、`StreamAllocation#connectionFailed(...)`（`HttpEngine#close` L448 / L429、`StreamAllocation#recover` L322/L304/L314、`findHealthyConnection` L131/L132） | 异常/不可复用路径通过 `noNewStreams()` 或 `connectionFailed(...)` 置 `noNewStreams = true` 驱逐连接（如 `fix` 中 `recover` L314 受 L313 守卫直接控制），独立于正常 `release()` 归还路径。 |

## A+B 联合复验

2026-12-08 在 Windows 上使用 Temurin JDK 17.0.21、Soot 4.5.0、Okio 1.6.0，以深度 1 重跑。脚本从四个本地 Git 对象构建带行号的 JAR，生成 A 的 `change_set` 并接入 B。四侧核对了完整提交号、直接父提交、构建清单、实际 JAR 哈希和 Okio 哈希。

| 核对项 | 引入 `3b44fa37^ → 3b44fa37` | 修复 `51e4e398^ → 51e4e398` |
|---|---|---|
| Git 与 A | 12 个 Java 文件、169 条变更、3,824 条语句对应。用 Git 补丁核对变更位置，用两侧 `javap -p -s -l` 确认 `isRecoverable(IOException)` 的返回行由 L349 对应到 L326，旧侧另有 `RouteException` 重载。 | 5 个 Java 文件、30 条变更、1,709 条语句对应。用 Git 补丁及两侧 `javap` 核对 L336 的返回语句，JVM 描述符由 `(Ljava/io/IOException;)Z` 变为 `(Ljava/io/IOException;Z)Z`。两组均保留搬迁歧义诊断。 |
| B 的影响定位 | 旧 / 新侧 476 / 458 个锚点、738 / 745 条 CFG 处理器异常边。新侧 `c44` 的前向证据从 `Call.getResponse` L294 的接收者定义，经实参到形参依赖到达 `HttpEngine.recover` 内的 `close()`。 | 旧 / 新侧各 262 个锚点、535 条 CFG 处理器异常边。新侧 `c28` 展示 `StreamAllocation.recover` L319 的条件经返回值影响 `HttpEngine.recover`，再到 `close()`。 |
| `close()` 的逐锚点切片 | 旧 L379 / 新 L357 各自保留 L375 / L353 未改重试守卫，切片有 223 / 221 个节点（无孤立 `CALL_OUTCOME`）。切片两端都在的 CFG 处理器异常边各有 8 条。 | 两侧 L361 各自保留 L357 未改重试守卫，切片有 221 / 225 个节点（无孤立 `CALL_OUTCOME`）。切片两端都在的 CFG 处理器异常边各有 8 条。 |

每侧都在 Git 补丁中核对了重试开关行未变，语句映射保留了同一开关。在四个示例切片中，PDG 的 `DATA_LOCAL` 从重试 getter 的结果到守卫，`CONTROL` 从守卫到 `close()`。引入组从 `Call.getResponse`、修复组从 `RealCall.getResponse` 保留了异常路径的控制依赖以及 `sendRequest()`、`readResponse()`、`HttpEngine.<init>` 等受深度截断边界影响的调用点。上述统计包括静态候选调用和异常出口。两组状态均为 `PARTIAL`，测试字节码缺失、未解析目标、同一行多候选、调用深度截断和未关联锚点等边界可按归档诊断复查。

原验证脚本会接受无效的语句映射候选和切片节点。复验已补上源码到 Jimple 候选的逐项核对、条件头捕获筛选校验、分端口守卫校验、切片节点与异常出口验证、孤立 `CALL_OUTCOME` 禁止检查、前向证据调用深度和四个示例的异常边及守卫验证。B 的集成测试也改用仓库内的临时目录，解决受限 Windows 环境下系统临时目录无法初始化测试 Git 仓库的问题。

从仓库根目录复验本机工件与当前归档。只重建并发布引入组时，使用 `-Pair introduce -Offline -Archive`。如需独立批次目录，可用 `-OutputRoot` 指定相对或绝对路径。

以下命令会重建快照。用 `./tools/m1-repro.ps1 -Pair both -InputRoot work/m1/out/b-history` 可重复分析、归档比对和锚点展开。脚本将工具版本和输入 JAR 的哈希写入日志。本轮最新复现日志为 [repro-20261208.log](repro-20261208.log)（此前历史日志见 [repro-bytecode-evidence.log](repro-bytecode-evidence.log)、[repro-declarations-20261205.log](repro-declarations-20261205.log) 与 [repro-20261202.log](repro-20261202.log)）。

```powershell
$env:JAVA_HOME = (Resolve-Path .assets/tools/jdk17).Path
./tools/m1.ps1 -Action Build
./work/m1/run_b_history.ps1 -Pair both
python work/m1/verify_b_evidence.py --root work/m1/out/b-history `
  --history .assets/work/upstream/okhttp-git --artifacts --compare-archive
python -m unittest discover -s work/m1 -p 'test_*.py' -v
```

从归档展开两个代表性锚点。

```powershell
python work/m1/review_anchor.py docs/evidence/m1/b-history/introduce/program_analysis.json.gz --side new --exact-method 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;Lokio/Sink;)Lokhttp3/internal/http/HttpEngine;' --line 357 --change c44
python work/m1/review_anchor.py docs/evidence/m1/b-history/fix/program_analysis.json.gz --side new --exact-method 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;ZLokio/Sink;)Lokhttp3/internal/http/HttpEngine;' --line 361 --change c28
```
