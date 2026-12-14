# 项目进度

盘点日期为 2026-12-14。阶段编号采用 [算法方案 v4 §10](ALGORITHM-IMPLEMENTATION-v4.md#10-建议开发目录与验收顺序)。

| 范围 | 已有成果与证据 | 进度 |
|---|---|---|
| §10 第 1 步，回放 | 三案例、三版本、正常与故障条件共 18 次有效执行，已有断言结果和服务端记录。见 [验收报告](evidence/harness/ACCEPTANCE-step1-2.md) 和 [结果矩阵](evidence/harness/run-20261127-191222/summary.md)。 | 首轮验收完成。正式实验所需的重复执行与版本顺序交替待做。 |
| §10 第 2 步，运行阶段对齐 | 11-27 归档批次 `191222` 按阶段判定为 18/18。11-30 `093241` 批次为 16/18，C2 连接超时条件未复验通过。阶段由版本族 hook 表映射，注入坐标为 `(logical, attempt, boundary)`。见 [11-27 对齐报告](evidence/harness/run-20261127-191222/align.md)。 | 首轮验收完成。源码语句与运行阶段的对应待 M1 接入。 |
| §10 第 3 步，M1 | 两组 OkHttp 历史提交已通过正式 A+B 入口离线重建与 **53 项自动化测试**验证（A 19 项 + B 29 项 + B 扩展 5 项）。已合入条件头候选筛选（`IF_HEADER_EXCLUDES_HANDLER`）、分端口守卫（`guard_analysis_version: 1`）与结构化分支极性视图（`guard_details`）、`DEPTH_CUTOFF_SUMMARY` 截断连通性、`change_set.json` 确定性有序输出、修复提交专用 `okhttp-3.3.0-early.hooks`、三层语句统计口径（2026-12-12 归档刷新：全量 AST 95.8%/95.2%、可执行语句 99.6%/99.6%、Jimple 可直连语句 **100.0%/100.0%** 且未知漏配为 0，锚点 524/501 与 264/264），以及 Java 8 Lambda 合成方法定位（`LAMBDA_SYNTHETIC`）、多行声明/调用 `BYTECODE_INVOCATION`、语句范围回退与间接种子（`ENCLOSING_STATEMENT`、`seed_evidence.py`）、局部声明的构造/字面量赋值追踪、`LambdaMetafactory` 跨 Lambda 建边（`LAMBDA_FACTORY` / `lambda_factory`）、同 JAR 按需自动扩展 `owners`（`expanded_owners` 与预算回退）、匿名类与局部类 JVM 二进制名解析及同侧 JAR 字节码元数据交叉校验（`JarClassIndex`）、无 hook 通用恢复阶段启发式识别（`recovery_stages.py` / `HEURISTIC_CANDIDATE`）。OkHttp 两组生产 `CODE` 变更侧 100% 取得切片种子。在 `http-upgrade-tasks-v0.6` 全部 42 个 Java 版本对（Apache HttpClient 4.x/5.x、OkHttp 3.x，110 条任务）上，12-12 无缓存全量重跑实现建图 **42/42（100%）**、全量 AST 语句双侧定位 **147,551/154,094（95.75%）**、可执行语句双侧定位 **147,551/148,262（99.52%）**、具体方法可执行 `CODE` 种子覆盖 **64,282/64,346（99.90%，其中 33/42 对达 100.00%）**、**235,886** 个受影响锚点中孤立 `CALL_OUTCOME = 0`、外层守卫保留 **93.47%**、异常边保留 **82.45%**、平均切片裁剪率 **97.86%**。见 [A+B 联合复验](evidence/m1/dependence-slicing.md#ab-联合复验)、[交叉审核记录](evidence/m1/dependence-slicing.md#交叉审核记录)、[跨库盲测报告](evidence/m1/blind-cross-library-20261209.md) 与 [M1 后续可完善项](m1/M1-IMPROVEMENTS.md)。 | **已冻结（2026-12-13）**。A、B 分别于 12 月 12 日和 13 日签字确认第 1–6 项增强后的 Java 静态分析基线。冻结标签约定为 `m1-freeze-20261213`，指向[双签提交 `bcc7445`](https://github.com/LuZijie678/recovery-regression/commit/bcc744529306b1013bb8d033aab0fae17010382c)。53/53 项测试通过，B 独立复算两组归档的 1,553 个锚点和 7,089 条变更关联，并复现 42 对跨库结果。详见 [B 侧复核记录](evidence/m1/b-review-20261213/README.md)。 |
| §10 第 4 步，M2 | 已起草 [M2 分工计划](m2/M2-PLAN.md) 与 [M2 接口契约草案](m2/M2-CONTRACT.md)，确定 A/B 边界与三段式 JSON 契约。 | 规划就绪，待进入检查点 1（接口样例对齐与原型开发）。 |
| §10 第 5–7 步 | 回放已具备手工案例执行和初步分类。历史 C3 分类仍把有意行为变更列为回归候选。 | M3 测试选择、M4 测试增强、完整 M5 判定与缩减、独立评估待做。 |

## 主仓迁入核验

- 27 个 JAR 均通过 SHA-256 校验。两个 M1 原型均用现有资产编译并运行，生成了新的 GumTree 和 Soot 文本报告。
- 2026-11-30 本机回环批次 `093241` 的阶段对齐为 16/18。C1 和 C3 的全部断言与 11-27 归档一致，C2 的三个正常组合也一致。C2 故障组首条路由记录到 `IOException`，2.7.5 未切换到备用地址，3.2.0 和 3.3.0 切换成功但均为 `no_correspondence`。本批次未复验通过 C2 连接超时条件。

## M1 证据中的几个边界

- 冻结范围包括第 1–6 项的 Java 静态分析实现、[M1 输出契约](m1/M1-CONTRACT.md)及版本化证据。B 使用 `9bd56cd` 复核，42 对结果均为 `PARTIAL`，除耗时外逐对汇总与 12 月 12 日记录一致。两组历史归档的 §4.6 三类资源释放核验见[验收记录](evidence/m1/dependence-slicing.md#交叉审核记录)。
- 跨库样本中 134 处 Lambda 或方法引用创建点有 129 处实现目标入图，实际回调调用边命中 0 处。局部唯一绑定已通过受控测试。`RETRY` 候选中发现资源清理和缓存遍历误报，M2 使用候选前需核实请求身份和重试条件。
- `L336` 的单锚点报告是 **6 个 PDG 节点、8 条语句**。全部锚点合并后覆盖 19/19 条语句。历史说明混用了节点数与语句数，以 [原始 Soot 报告](evidence/m1/reports/soot-320-isRecoverable.txt) 为准。
- `.assets/work/upstream/okhttp-git` 保存两组提交的 Git 对象。两组 `change_set` 均记录完整提交号与同源主代码 JAR 的哈希。历史发布版 JAR 继续用于各自的回放样本。
- A 的 JSON 按 JVM 描述符区分重载，支持匿名类与局部类二进制名解析及 JAR 交叉校验，并标记注释和搬迁歧义。联合复验核对了跨方法证据和未变更外层守卫。M1 为纯静态分析，测试类缺少字节码、无指针分析堆近似（`HEAP_SCOPE_LIMIT`）、开放虚分派与未唯一回溯的动态调用摘要（`CALL_TARGET_INCOMPLETE`）及深度截断（`DEPTH_LIMIT`）等限制可在归档诊断中定位，具体分支可达性留待 M2 与运行回放确认。
- 跨库盲测与归档同步状态：① 2026-12-12 已按 M1 第 1–6 项最新代码完成 `docs/evidence/m1/b-history/`、`statement-evidence.json`、`history-statistics.json` 与 42 个 Java 版本对 [blind-cross-library-summary.json](evidence/m1/blind-cross-library-summary.json) 的全量无缓存重跑刷新；② 42 对具体方法可执行 `CODE` 种子覆盖率为 **99.90%（64,282/64,346）**，本轮剩余 64 侧。旧分母下的 36 侧核查结论见 [逐侧明细](evidence/m1/seed-unmapped-20261212.json)；③ 13 个 OkHttp 4.x / 3→4 版本对含 Kotlin 主源码，超出当前 JDT `.java` 解析范围（`KOTLIN_OUT_OF_SCOPE`）。详情见 [跨库盲测报告](evidence/m1/blind-cross-library-20261209.md)。

[文档总索引](README.md) · [M1 执行计划](m1/M1-PLAN.md) · [M2 执行计划](m2/M2-PLAN.md)
