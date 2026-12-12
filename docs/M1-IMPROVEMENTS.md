# M1 后续可完善项清单与难度排序

- 整理日期：2026-12-12
- 路径基准：本文档位于主仓 `docs/`，Markdown 链接相对于本文件。
- 验收基线：M1 已完成纯静态 A+B 联合验收与双签（36/36 自动化测试通过，OkHttp 两组历史提交生产 `CODE` 变更侧 100% 取得切片种子），并完成 42 个跨库 Java 版本对无特判盲测（建图 42/42、可执行语句双侧定位 99.52%、具体方法可执行 `CODE` 种子覆盖 98.29%、225,215 锚点孤立 `CALL_OUTCOME = 0`）。详见 [项目进度](STATUS.md) 与 [跨库盲测报告](evidence/m1/blind-cross-library-20261209.md)。
- 2026-12-12 复核：45/45 自动化测试通过（A 17 项 + B 28 项）。按原分母计算，具体方法可执行 `CODE` 种子覆盖率为 99.94%，剩余 36 侧见第 2 项；同日无缓存完整重跑 4 个跨库试点版本对全部达 100.00% 可执行 `CODE` 种子覆盖、孤立 `CALL_OUTCOME = 0`。

---

## 一、全部可完善项（按执行难度从低到高排序）

以下共梳理 **9 项**。其中 [跨库盲测报告](evidence/m1/blind-cross-library-20261209.md) 中“可执行 `CODE` 种子残余项”归并为第 2 项 **“补充 `CODE` 种子定位”**。除该项与第 9 项 **“Kotlin 语言支持”** 外，另有 **7 项**可完善方向。

| 排序 | 难度 | 状态 | 完善项 | 涉及模块 | 当前现状 | 改进思路与预期收益 |
|---:|:---:|:---:|---|---|---|---|
| 1 | ★☆☆☆☆ | 待做 | **面向 M2 的切片导出增强** | B 侧 [analyze_changes.py](../work/m1/analyze_changes.py)、[M1-CONTRACT.md](M1-CONTRACT.md) | 当前 `affected_calls` 仅输出节点 ID 集合（`backward_slice`、`guards_by_port`、`direct_control_guards`），M2 接入时需自行拼接 `branches` 与 `cfg_edges`。 | 在导出层直接将 `branches`（`TRUE`/`FALSE`/switch 值）与守卫节点关联，输出带分支极性的结构化守卫视图，降低 M2 构造路径条件的对接成本。 |
| 2 | ★★☆☆☆ | **已完成** | **补充 `CODE` 种子定位** | A 侧 [JavaSource.java](../work/m1/src/cn/wu/m1/gt/JavaSource.java)、[ChangeSet.java](../work/m1/src/cn/wu/m1/gt/ChangeSet.java) + B 侧 [analyze_changes.py](../work/m1/analyze_changes.py)、[seed_evidence.py](../work/m1/seed_evidence.py) | 已补齐 `ENCLOSING_STATEMENT` 语句范围回退、同行嵌套 Lambda 消歧、间接种子核验及局部声明构造/字面量赋值追踪。原盲测分母复核达 **61,930 / 61,966（99.94%）**，4 对试点无缓存完整重跑全部达 **100.00%**；剩余 36 侧见[成因拆解](evidence/m1/blind-cross-library-20261209.md#未定位原因与处理建议)及[逐侧明细](evidence/m1/seed-unmapped-20261212.json)。 | 功能已收口，剩余 36 侧保留诊断、无须补种子。仅余可选工程收尾：按需用 `--all-java` 全量重跑刷新 42 对总表锚点统计。 |
| 3 | ★★☆☆☆ | 待做 | **接通 `invokedynamic` / Lambda 调用边** | B 侧 [JimpleGraph.java](../work/m1/src/cn/wu/m1/soot/JimpleGraph.java)、[dependence.py](../work/m1/dependence.py) | Lambda 体内变更已通过 `LAMBDA_SYNTHETIC` 取得种子，但 `DynamicInvokeExpr` 调用点本身一律标为 `UNRESOLVED` + `UNKNOWN_CALL_SUMMARY`，跨 Lambda 边界的切片会断在摘要处。 | 使用 ASM 读取 `.class` 的 `BootstrapMethods` 属性中 `LambdaMetafactory` 指向的实际目标方法（`lambda$*` 或方法引用目标），补齐“调用者 → Lambda 合成方法体”的跨过程边。 |
| 4 | ★★☆☆☆ | 待做 | **同 JAR 内按需自动扩展 `owners`** | B 侧 [analyze_changes.py](../work/m1/analyze_changes.py)、[JimpleGraph.java](../work/m1/src/cn/wu/m1/soot/JimpleGraph.java) | 默认仅分析变更文件及 hook 涉及的类；若关键配置/守卫方法位于未变更类（如 `OkHttpClient.retryOnConnectionFailure()`），需手动传 `--old-owner` / `--new-owner` 才展开，否则落入 `UNKNOWN_CALL_SUMMARY`。 | 对同 JAR 内的直接调用或关键 getter 按需自动补拉被调类（配合节点/边数上限防图膨胀），减少人工干预与未解析摘要。 |
| 5 | ★★★☆☆ | 待做 | **匿名类与局部类的 JVM 二进制名解析** | A 侧 [JavaSource.java](../work/m1/src/cn/wu/m1/gt/JavaSource.java) | 当前局部类与匿名类的 JVM 二进制名留作未解析，导致位于匿名回调类内部的变更或语句难以直接落到 `$1/$2` 字节码类。 | 按 JDT 遍历顺序推算编译期 `$1/$2` / `$1LocalClass` 命名，或与同侧 JAR 类表交叉校验后回填二进制名，补齐匿名类内映射。 |
| 6 | ★★★☆☆ | 待做 | **去手工 hook 表的通用恢复阶段识别** | B 侧 [analyze_changes.py](../work/m1/analyze_changes.py) | 当前 `stage_candidates` 依赖库专用 `.hooks` 表（仅维护 OkHttp 系列）；在 HttpClient 4.x/5.x 等跨库盲测中无 hook 表，无法自动输出恢复阶段与候选注入点。 | 基于 JDK 标准网络/IO API（如 `Socket.connect`、`InputStream.read`、`IOException`/`SocketTimeoutException` 的 `catch` 块及循环重试结构）静态启发式标注通用候选阶段，减少对人工 hook 表的强依赖。 |
| 7 | ★★★★☆ | 待做 | **方法搬迁 / 重命名 / 拆分的跨重构语句对齐** | A 侧 [ChangeSet.java](../work/m1/src/cn/wu/m1/gt/ChangeSet.java) | 当前方法重命名或代码块跨方法/跨类搬迁仅留 `MOVE_MAPPING_UNRESOLVED` 诊断，无法在旧/新版之间建立跨重构语句对应。 | 升级跨方法/跨类 AST 匹配策略（参考 RefactoringMiner 思路，对搬迁/提取方法建立稳定映射），提升大规模重构升级下的新旧路径对比能力。 |
| 8 | ★★★★☆ | 待做 | **指针分析与跨多层堆依赖精化** | B 侧 [JimpleGraph.java](../work/m1/src/cn/wu/m1/soot/JimpleGraph.java)、[dependence.py](../work/m1/dependence.py) | 当前过程内字段采用弱更新且不区分接收者实例，数组统一归并为 `"[]"`，跨过程堆边只连直接 `caller ↔ callee`（超出记 `HEAP_SCOPE_LIMIT`），既有切片膨胀噪声，也存在跨多层包装方法的堆传播盲区。 | 引入轻量级过程内强更新与类型/接收者过滤，或进一步接入 Soot Spark 指针分析；需权衡全程序分析的时间/内存开销以及对不完整 classpath 的敏感度。 |
| 9 | ★★★★★ | 待做 | **Kotlin 语言支持** | A 侧前端 + B 侧映射与建图 | 当前 A 侧基于 Eclipse JDT 仅支持 `.java`，跨库数据集中 13 个 OkHttp 4.x / 3→4 版本对因含 Kotlin 主源码被标为 `KOTLIN_OUT_OF_SCOPE`。 | 需引入 Kotlin 编译器前端（PSI/K2）实现 AST 差异与语句对应，并在 B 侧适配 Kotlin 特有字节码（`inline` 函数 SMAP 行号映射、`$default` 默认参数合成方法、`suspend` 协程状态机切片），工作量最大。 |

---

## 二、推进优先级建议

1. **近期高性价比项（建议衔接 M2 前后完成）**：
   - **第 1 项（面向 M2 的切片导出增强）**：工作量很小，但能直接服务下游 M2 路径条件构造。
   - **第 6 项（通用恢复阶段识别）**：让 M1 在非 OkHttp 库上也能脱离手工 hook 表向 M2/M3 输出候选注入阶段。
2. **中期增强项（按需补齐）**：
   - **第 3、4、5 项**（`invokedynamic` 建边、同 JAR 自动扩展 `owners`、匿名类二进制名），可在遇到大量 Lambda 回调或外部配置开关阻断切片时按需落地。
3. **远期高成本项（暂不阻塞主线）**：
   - **第 7、8、9 项**（跨重构语句对齐、指针分析精化、Kotlin 支持）投入产出比偏低，建议等 M2–M5 端到端主链路跑通、明确实际瓶颈后再决定是否投入。
