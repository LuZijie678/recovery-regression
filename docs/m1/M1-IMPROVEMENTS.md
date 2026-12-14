# M1 后续可完善项清单与难度排序

- 2026-12-13 更新。**M1 Java 静态分析基线已冻结**，第 1–6 项纳入本次冻结，第 7–9 项留待 M2–M5 主链路跑通后按需评估。
- 路径基准：本文档位于主仓 `docs/m1/`，Markdown 链接相对于本文件。
- 早期验收记录（第 1–6 项增强前）。M1 已完成纯静态 A+B 联合验收与双签（36/36 自动化测试通过，OkHttp 两组历史提交生产 `CODE` 变更侧 100% 取得切片种子），并完成 42 个跨库 Java 版本对无特判盲测（建图 42/42、可执行语句双侧定位 99.52%、具体方法可执行 `CODE` 种子覆盖 98.29%、225,215 锚点孤立 `CALL_OUTCOME = 0`）。详见 [项目进度](../STATUS.md) 与 [跨库盲测报告](../evidence/m1/blind-cross-library-20261209.md)。
- 2026-12-12 复核与全量重跑：53/53 自动化测试通过（A 19 项 + B 29 项 + B 扩展 5 项），M1 第 1–6 项已全部完成并同步刷新 OkHttp 历史归档与 42 个跨库 Java 版本对总表（建图 42/42、可执行语句双侧定位 99.52%、具体方法可执行 `CODE` 种子覆盖 **64,282/64,346 = 99.90%**、**235,886** 锚点孤立 `CALL_OUTCOME = 0`）。
- A 于 2026-12-12 签字，B 于 2026-12-13 基于 `9bd56cd` 完成复核并签字。冻结标签约定为 `m1-freeze-20261213`，指向[双签提交 `bcc7445`](https://github.com/LuZijie678/recovery-regression/commit/bcc744529306b1013bb8d033aab0fae17010382c)，详见[交叉审核记录](../evidence/m1/dependence-slicing.md#交叉审核记录)和 [B 侧复核证据](../evidence/m1/b-review-20261213/README.md)。B 重跑的 42 对静态分析结果均为 `PARTIAL`，除耗时外逐对汇总与 12 月 12 日记录一致。

---

## 一、全部可完善项（按执行难度从低到高排序）

以下共梳理 **9 项**。其中 [跨库盲测报告](../evidence/m1/blind-cross-library-20261209.md) 中“可执行 `CODE` 种子残余项”归并为第 2 项 **“补充 `CODE` 种子定位”**。除该项与第 9 项 **“Kotlin 语言支持”** 外，另有 **7 项**可完善方向。

| 排序 | 难度 | 状态 | 完善项 | 涉及模块 | 当前现状 | 改进思路与预期收益 |
|---:|:---:|:---:|---|---|---|---|
| 1 | ★☆☆☆☆ | **已完成** | **面向 M2 的切片导出增强** | B 侧 [analyze_changes.py](../../work/m1/analyze_changes.py)、[dependence.py](../../work/m1/dependence.py)、[M1-CONTRACT.md](M1-CONTRACT.md) | 已在 `affected_calls` 输出按守卫节点排序的 `guard_details[]`（含 `node`、`ports`、`branches`、`direct_labels`），并已由 [test_b_extensions.py](../../work/m1/test_b_extensions.py) 覆盖 if 极性与 switch 共享后继标签回归测试。 | 功能已收口：M2 可直接读取带分支极性的结构化守卫视图，无需自行拼接 `branches` 与 `cfg_edges`。 |
| 2 | ★★☆☆☆ | **已完成** | **补充 `CODE` 种子定位** | A 侧 [JavaSource.java](../../work/m1/src/cn/wu/m1/gt/JavaSource.java)、[ChangeSet.java](../../work/m1/src/cn/wu/m1/gt/ChangeSet.java) + B 侧 [analyze_changes.py](../../work/m1/analyze_changes.py)、[seed_evidence.py](../../work/m1/seed_evidence.py) | 已补齐 `ENCLOSING_STATEMENT` 语句范围回退、同行嵌套 Lambda 消歧、间接种子核验及局部声明构造/字面量赋值追踪。12-12 无缓存全量 42 对重跑达 **64,282 / 64,346（99.90%，33/42 对 100.00%）**，本轮剩余 64 侧。旧分母下的 36 侧成因见[复核拆解](../evidence/m1/blind-cross-library-20261209.md#未定位原因与处理建议)及[逐侧明细](../evidence/m1/seed-unmapped-20261212.json)。 | 功能与全量 42 对总表刷新均已收口。 |
| 3 | ★★☆☆☆ | **已完成** | **接通 `invokedynamic` / Lambda 调用边** | B 侧 [JimpleGraph.java](../../work/m1/src/cn/wu/m1/soot/JimpleGraph.java)、[dependence.py](../../work/m1/dependence.py)、[M1-CONTRACT.md](M1-CONTRACT.md) | 已通过 ASM 读取 `LambdaMetafactory.metafactory / altMetafactory` 的实现句柄（`resolution=LAMBDA_FACTORY`、`lambda_target`、`sam`、`handle_kind`、`lambda_entry`）；同方法内函数式接口调用可唯一回溯至创建点时，经 `lambda_factory` 连接入口、捕获量/实参、正常返回与异常返回，其余多来源/虚方法引用保持保守摘要。已由 [test_b_extensions.py](../../work/m1/test_b_extensions.py) 回归验证。 | 同方法内唯一绑定已通过受控测试。跨库样本中 134 处创建点有 129 处实现目标入图，实际回调调用边命中 0 处。跨方法传递的回调仍需单独验证。 |
| 4 | ★★☆☆☆ | **已完成** | **同 JAR 内按需自动扩展 `owners`** | B 侧 [analyze_changes.py](../../work/m1/analyze_changes.py)、[JimpleGraph.java](../../work/m1/src/cn/wu/m1/soot/JimpleGraph.java)、[dependence.py](../../work/m1/dependence.py) | 已实现从 `requested_owners` 出发的同 JAR 一跳自动扩展（`expanded_owners`，优先方法引用目标与布尔 getter），默认每侧限制额外 8 类、4,000 节点、20,000 边，超限时记录 `OWNER_LIMIT` / `OWNER_GRAPH_LIMIT` 并按初始范围回退重建，支持 `--owner-limit 0` 关闭。已由 [test_b_extensions.py](../../work/m1/test_b_extensions.py) 回归验证。 | 功能已收口：自动补拉同 JAR 内未变更配置/守卫类并防止图膨胀，减少人工 `--old-owner` / `--new-owner` 干预。 |
| 5 | ★★★☆☆ | **已完成** | **匿名类与局部类的 JVM 二进制名解析** | A 侧 [JavaSource.java](../../work/m1/src/cn/wu/m1/gt/JavaSource.java)、[JarClassIndex.java](../../work/m1/src/cn/wu/m1/gt/JarClassIndex.java)、[ChangeSet.java](../../work/m1/src/cn/wu/m1/gt/ChangeSet.java)、[change_set.py](../../work/m1/change_set.py) | 已实现基于 JDT 先序遍历的 `$1/$2` 与 `$1LocalClass`（含枚举常量匿名体、嵌套匿名/局部/成员类）JVM 二进制名推算，并在提供同侧 JAR 时通过类表及字节码元数据（行号范围、超类/接口、非构造器方法签名、排除 `ACC_SYNTHETIC`）交叉校验回填；匿名类与局部类构造器不猜测捕获参数描述符，JAR 中缺失对应类时保持未解析。已补 A 侧单测与 A+B 联合切片回归测试。 | 功能已收口：位于匿名回调类与局部类方法内的变更与语句可直接落到 `$1/$1Local` 字节码类并自动进入 B 侧 `owners` 与后向切片。 |
| 6 | ★★★☆☆ | **已完成** | **去手工 hook 表的通用恢复阶段识别** | B 侧 [recovery_stages.py](../../work/m1/recovery_stages.py)、[analyze_changes.py](../../work/m1/analyze_changes.py)、[M1-CONTRACT.md](M1-CONTRACT.md) | 无有效 hook 表时保留 `HOOK_TABLE_UNAVAILABLE` 并自动调用 `infer_stages` 生成 `HEURISTIC_CANDIDATE`，覆盖 `CONNECT` / `READ_RESP`（`JDK_IO_SIGNATURE`）、`RECOVER_EXCEPTION`（`IO_CATCH`）与 `RETRY`（`IO_HANDLER_REENTRY`）四类静态阶段并汇总 `stage_comparison`。已由 [test_b_extensions.py](../../work/m1/test_b_extensions.py) 回归验证。 | 42 对中有 39 对的锚点关联到候选阶段。`RETRY` 存在资源清理和缓存遍历误报，M2/M3 使用前需核对请求身份与重试条件。 |
| 7 | ★★★★☆ | 待做 | **方法搬迁 / 重命名 / 拆分的跨重构语句对齐** | A 侧 [ChangeSet.java](../../work/m1/src/cn/wu/m1/gt/ChangeSet.java) | 当前方法重命名或代码块跨方法/跨类搬迁仅留 `MOVE_MAPPING_UNRESOLVED` 诊断，无法在旧/新版之间建立跨重构语句对应。 | 升级跨方法/跨类 AST 匹配策略（参考 RefactoringMiner 思路，对搬迁/提取方法建立稳定映射），提升大规模重构升级下的新旧路径对比能力。 |
| 8 | ★★★★☆ | 待做 | **指针分析与跨多层堆依赖精化** | B 侧 [JimpleGraph.java](../../work/m1/src/cn/wu/m1/soot/JimpleGraph.java)、[dependence.py](../../work/m1/dependence.py) | 当前过程内字段采用弱更新且不区分接收者实例，数组统一归并为 `"[]"`，跨过程堆边只连直接 `caller ↔ callee`（超出记 `HEAP_SCOPE_LIMIT`），既有切片膨胀噪声，也存在跨多层包装方法的堆传播盲区。 | 引入轻量级过程内强更新与类型/接收者过滤，或进一步接入 Soot Spark 指针分析；需权衡全程序分析的时间/内存开销以及对不完整 classpath 的敏感度。 |
| 9 | ★★★★★ | 待做 | **Kotlin 语言支持** | A 侧前端 + B 侧映射与建图 | 当前 A 侧基于 Eclipse JDT 仅支持 `.java`，跨库数据集中 13 个 OkHttp 4.x / 3→4 版本对因含 Kotlin 主源码被标为 `KOTLIN_OUT_OF_SCOPE`。 | 需引入 Kotlin 编译器前端（PSI/K2）实现 AST 差异与语句对应，并在 B 侧适配 Kotlin 特有字节码（`inline` 函数 SMAP 行号映射、`$default` 默认参数合成方法、`suspend` 协程状态机切片），工作量最大。 |

---

## 二、推进优先级建议

1. **已完成项（第 1–6 项）**：
   - 第 1 项（面向 M2 的 `guard_details` 切片导出增强）、第 2 项（`CODE` 种子定位补齐）、第 3 项（`invokedynamic` / `LambdaMetafactory` 调用边）、第 4 项（同 JAR 按需扩展 `owners`）、第 5 项（匿名类与局部类 JVM 二进制名解析）与第 6 项（无 hook 通用恢复阶段识别）均已落地并通过 53/53 自动化测试。
2. **远期高成本项（第 7–9 项，暂不阻塞主线）**：
   - **第 7、8、9 项**（跨重构语句对齐、指针分析精化、Kotlin 支持）投入产出比偏低，建议等 M2–M5 端到端主链路跑通、明确实际瓶颈后再决定是否投入。
