# M1 B 历史验收记录

以研究仓库 `96e9b21feb5d4fd7c221e3a0a4e1b88323b0a893` 上的 A 模块为输入生产者。四个快照均从上游 Git 对象提取，使用仓库已有的 `build_okhttp_snapshot.py` 构建。运行环境为 Linux、Amazon Corretto JDK 17.0.21.1、PowerShell 7.4.19、Python 3.12.14、锁定的 Soot 4.5.0 和 Okio 1.6.0。分析调用深度设为 1，四侧实际均到达 1。Windows 使用步骤见[代码导读](../../../work/m1/B-GUIDE.md)。

| 历史样本 | A 变更数 | A 语句对应数 | 旧 / 新方法图 | 旧 / 新受影响锚点 | 旧 / 新 CFG 处理器异常边 | 完整输出 |
|---|---:|---:|---:|---:|---:|---|
| 引入 | 179 | 3,824 | 221 / 216 | 453 / 433 | 738 / 745 | [program_analysis.json.gz](b-history/introduce/program_analysis.json.gz) |
| 修复 | 30 | 1,709 | 123 / 123 | 244 / 244 | 535 / 535 | [program_analysis.json.gz](b-history/fix/program_analysis.json.gz) |

两组总状态均为 `PARTIAL`。锚点数按每侧唯一编号统计，包含调用、显式逸出 throw 或方法异常出口。两个版本即使数量相等，调用目标、守卫或依赖证据也可能不同。处理器异常边按 `cfg_edges` 中的 `EXCEPTION` 统计，逸出方法的 `ESCAPE` 另行存放。

## 工件溯源

| 样本与侧 | 完整上游提交 | 本次 JAR 的 SHA-256 |
|---|---|---|
| 引入旧 | `00c9db7859ed4edac380b25c3be61afd9ece0e5d` | `cc8c1f0553f90c0947ef7ec42dfda67d052c4485194f2c0b389ecfdde68a9b32` |
| 引入新 | `3b44fa37675c1d68298283ae4b8b45cd5771888d` | `42e163369e231d8f51e4686669fa7607b8667b2c804b77aeaf7a746f1a8dc8a5` |
| 修复旧 | `c9ad163e92fe252f23b743d694f68967a29eae7c` | `5e08850b948743cb9ba7695e28abf693bee1e5b3bb45087b92b7e631fd9f515d` |
| 修复新 | `51e4e39842596ece3d0d2c327911a7702607cb3e` | `f911234986b99c8a85f3b01d12589a34e2aae15cc07731da11f8450f4a02b9dc` |

本次重建的哈希与[先前 A 组记录](diff-mapping.md)不同。本次每一侧由同次重建 JAR、构建清单、A 的 `change_set` 与 B 的实测哈希串联。归档保留各侧 JDK、构建来源和适配记录。将 A 原记录与本次 JAR 混用会触发哈希不匹配。

## 四处源码对照

| 样本与侧 | 切片锚点 | 同一方法内保留下来的未改重试开关 |
|---|---|---|
| 引入旧 | `HttpEngine.recover(IOException,Sink)` 第 379 行的 `close()` | 第 375 行 `client.getRetryOnConnectionFailure()` |
| 引入新 | 同重载第 357 行的 `close()` | 第 353 行的同一开关 |
| 修复旧 | `HttpEngine.recover(IOException,Sink)` 第 361 行的 `close()` | 第 357 行 `client.retryOnConnectionFailure()` |
| 修复新 | `HttpEngine.recover(IOException,boolean,Sink)` 第 361 行的 `close()` | 第 357 行的同一开关 |

修复新版可复查 `c28`。在 A 给出的第 319 行多个 Jimple 候选中，有一个条件能影响 `StreamAllocation.recover` 的返回。该返回沿匹配调用点进入 `HttpEngine.recover`，影响第 353 行的判断；第 357 行外层重试开关又控制第 361 行 `close()`。示例前向证据经过外部 getter 的 `UNKNOWN_CALL_SUMMARY`。后向切片列出该 getter 调用和条件跳转，外部方法体仍有解析范围限制。

引入组两侧均使用现有 3.2.0 族 hook 表按字节码逐条试配。当时已有 `okhttp3` 包名，入口类仍为 `okhttp3.Call`，表中的 `RealCall.execute` 无法命中，因此 `LIB_CALL` 为 `NO_CORRESPONDENCE`。同一份报告仍有 `RECOVER` 等可识别阶段。修复组旧侧使用 3.2.0 表，新侧使用 3.3.0 表，`RECOVER` 两侧均有证据；新表没有 `SA_RECOVER_DECISION`，该比较项保留缺项。历史提交和发布版本分别记录，hook 仅作为候选规则。

## 怎样读 PARTIAL

- 引入组旧侧 80 条、新侧 57 条变更取得至少一个 Jimple 单元；修复组每侧各 8 条。分母含注释、只属于另一侧的增删、类级位置和测试变更，因此这些数字不宜直接当作代码映射准确率。
- JAR 只包含三个主代码模块。源代码变更中的测试类等没有同侧字节码。引入组每侧各有 9 个请求类未进入 JAR，修复组每侧各有 2 个。相关类、未映射的位置和所属变更保留在报告中。
- 默认只展开所选类中的具体方法。外部 getter、开放虚分派、未解析调用、堆传播范围及深度截断均有诊断。实际取得的四侧方法图中，本次未出现 `GRAPH_UNAVAILABLE`。上述范围约束仍会扩大或缩小静态候选集合。
- 每份归档均保留可解释的空结果语义。受控用例中，Git 提交与工件一致、所有变更均已定位的纯计算方法可得到 `OK` 和空的 `affected_calls`。在行号缺失的用例中则为 `PARTIAL`，两侧 JAR 均对调时为 `FAILED`。

## 验证与复核

从仓库根目录运行：

```powershell
python work/m1/verify_b_evidence.py
python work/m1/review_anchor.py docs/evidence/m1/b-history/fix/program_analysis.json.gz --side new --method 'HttpEngine#recover' --line 361 --change c28
```

第一条命令对两组四侧进行检查，包括提交及声明哈希关联、图引用、每条前向证据的起点和终点、边连续性、调用返回配对、守卫的切片归属、hook 引用与四处指定的源码守卫。第二条命令把单个锚点的证据展开为带源码行的语句。需要独立重建时运行 `work/m1/run_b_history.ps1`，再将 `--root work/m1/out/b-history` 传给验证脚本。

在同一套工具中，A 的 9 项集成测试、B 的 6 项测试均通过。B 覆盖 A 的手写样例与重载、同一源码行多个候选、完整溯源下的空结果、错 JAR、不含行号、注释过滤、实际跨调用返回、受控外层守卫、异常处理、字段写入到被调用方法、深度截断、调用点匹配，以及阶段可对应和不可对应两类。另已用 Soot 原型读取发布版 3.2.0 的 `StreamAllocation.isRecoverable` 作为基线。

团队交叉审核时可由 A 从 Git diff 选定变更和同次 JAR，由 B 展开同一变更的前向证据及逐锚点守卫。双方审核与合并记录由实际参与者填写。
