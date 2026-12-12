# 项目进度

盘点日期为 2026-12-12。阶段编号采用 [算法方案 v4 §10](ALGORITHM-IMPLEMENTATION-v4.md#10-建议开发目录与验收顺序)。

| 范围 | 已有成果与证据 | 进度 |
|---|---|---|
| §10 第 1 步，回放 | 三案例、三版本、正常与故障条件共 18 次有效执行，已有断言结果和服务端记录。见 [验收报告](evidence/harness/ACCEPTANCE-step1-2.md) 和 [结果矩阵](evidence/harness/run-20261127-191222/summary.md)。 | 首轮验收完成。正式实验所需的重复执行与版本顺序交替待做。 |
| §10 第 2 步，运行阶段对齐 | 11-27 归档批次 `191222` 按阶段判定为 18/18。11-30 `093241` 批次为 16/18，C2 连接超时条件未复验通过。阶段由版本族 hook 表映射，注入坐标为 `(logical, attempt, boundary)`。见 [11-27 对齐报告](evidence/harness/run-20261127-191222/align.md)。 | 首轮验收完成。源码语句与运行阶段的对应待 M1 接入。 |
| §10 第 3 步，M1 | 两组 OkHttp 历史提交已通过正式 A+B 入口离线重建与 **45 项自动化测试**验证（A 17 项 + B 28 项）。已合入条件头候选筛选（`IF_HEADER_EXCLUDES_HANDLER`）、分端口守卫（`guard_analysis_version: 1`）、`DEPTH_CUTOFF_SUMMARY` 截断连通性、`change_set.json` 确定性有序输出、修复提交专用 `okhttp-3.3.0-early.hooks`、三层语句统计口径（全量 AST 96.0%/95.3%、可执行语句 99.6%/99.6%、Jimple 可直连语句 **100.0%/100.0%** 且未知漏配为 0），以及 Java 8 Lambda 合成方法定位（`LAMBDA_SYNTHETIC`）、多行声明/调用 `BYTECODE_INVOCATION`、语句范围回退与间接种子（`ENCLOSING_STATEMENT`、`seed_evidence.py`）和局部声明的构造/字面量赋值追踪。OkHttp 两组生产 `CODE` 变更侧 100% 取得切片种子。在 `http-upgrade-tasks-v0.6` 全部 42 个 Java 版本对（Apache HttpClient 4.x/5.x、OkHttp 3.x，110 条任务）上：12-09 无特判全量基线实现建图 42/42（100%）、可执行语句双侧定位 99.52%、可执行 `CODE` 种子覆盖 98.29%、225,215 个受影响锚点中孤立 `CALL_OUTCOME = 0`、外层守卫保留 93.61%、异常边保留 81.84%、平均切片裁剪率 97.20%；12-12 补齐种子定位后按原分母复核覆盖率达 **99.94%（61,930/61,966，剩余 36 侧均已核查无需补种子）**，且当前代码无缓存重跑 4 对试点全部达 **100.00%** 可执行 `CODE` 种子覆盖、孤立 `CALL_OUTCOME = 0`（`httpclient 4.5.13→4.5.14` 锚点 376→386、`4.5.3→4.5.11` 锚点 9,937→9,979）。见 [A+B 联合复验](evidence/m1/dependence-slicing.md#ab-联合复验)、[交叉审核记录](evidence/m1/dependence-slicing.md#交叉审核记录)、[跨库盲测报告](evidence/m1/blind-cross-library-20261209.md) 与 [M1 后续可完善项](M1-IMPROVEMENTS.md)。 | 两组历史联合验收与双签完成，静态报告均为 `PARTIAL`；当前完整测试 45/45 通过，种子定位缺口已关闭。A、B 双方均已完成交叉审核签字（`a63f4c3` 基线），B 已对 `cf2e4ce` 三层统计另行复核并签字，见 [补充审核记录](evidence/m1/b-review-20261209/README.md)。 |
| §10 第 4 步，M2 | 尚未开始实现。 | 有界 Java 路径执行、路径条件求解及与 M1、运行回放的衔接待实现。 |
| §10 第 5–7 步 | 回放已具备手工案例执行和初步分类。历史 C3 分类仍把有意行为变更列为回归候选。 | M3 测试选择、M4 测试增强、完整 M5 判定与缩减、独立评估待做。 |

## 主仓迁入核验

- 27 个 JAR 均通过 SHA-256 校验。两个 M1 原型均用现有资产编译并运行，生成了新的 GumTree 和 Soot 文本报告。
- 2026-11-30 本机回环批次 `093241` 的阶段对齐为 16/18。C1 和 C3 的全部断言与 11-27 归档一致，C2 的三个正常组合也一致。C2 故障组首条路由记录到 `IOException`，2.7.5 未切换到备用地址，3.2.0 和 3.3.0 切换成功但均为 `no_correspondence`。本批次未复验通过 C2 连接超时条件。

## M1 证据中的几个边界

- `L336` 的单锚点报告是 **6 个 PDG 节点、8 条语句**。全部锚点合并后覆盖 19/19 条语句。历史说明混用了节点数与语句数，以 [原始 Soot 报告](evidence/m1/reports/soot-320-isRecoverable.txt) 为准。
- `.assets/work/upstream/okhttp-git` 保存两组提交的 Git 对象。两组 `change_set` 均记录完整提交号与同源主代码 JAR 的哈希。历史发布版 JAR 继续用于各自的回放样本。
- A 的 JSON 按 JVM 描述符区分重载，并标记注释和搬迁歧义。联合复验核对了跨方法证据和未变更外层守卫。M1 为纯静态分析，测试类缺少字节码、无指针分析堆近似（`HEAP_SCOPE_LIMIT`）、开放虚分派与 `invokedynamic` 摘要（`CALL_TARGET_INCOMPLETE`）及深度截断（`DEPTH_LIMIT`）等限制可在归档诊断中定位，具体分支可达性留待 M2 与运行回放确认。
- 跨库盲测与归档同步边界：① 12-12 种子定位补齐后，42 个 Java 版本对按原分母复核覆盖率为 **99.94%（61,930/61,966）**，剩余 **36 侧**已逐条核查归类并保留诊断，均无需补种子（详见 [逐侧明细](evidence/m1/seed-unmapped-20261212.json)）；② 13 个 OkHttp 4.x / 3→4 版本对含 Kotlin 主源码，超出当前 JDT `.java` 解析范围（`KOTLIN_OUT_OF_SCOPE`）；③ 42 对全量盲测表（12-09 基线）与 `docs/evidence/m1/b-history/`（12-08 归档）尚未按 12-12 新 schema 全量重跑刷新——实测当前代码重建两组 OkHttp 历史对时，4 个 JAR 哈希、全部锚点/切片/守卫与诊断均与归档一致，仅因新增种子元数据字段导致 `verify_b_evidence.py --compare-archive` 字节比对不同。详情见 [跨库盲测报告](evidence/m1/blind-cross-library-20261209.md)。

[M1 执行计划](M1-PLAN.md)
