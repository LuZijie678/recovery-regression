# M1 B 历史验收记录

2026-12-01 完成两组 [A+B 联合复验](#ab-联合复验)。2026-12-02 使用引入组专用 hook 表重新归档引入组。

修复组归档使用研究仓库 `96e9b21feb5d4fd7c221e3a0a4e1b88323b0a893` 上的 A 模块，运行环境为 Linux、Amazon Corretto JDK 17.0.21.1、PowerShell 7.4.19 和 Python 3.12.14。引入组当前归档使用 Windows 和 Temurin JDK 17.0.21。四个快照均由 `build_okhttp_snapshot.py` 从上游 Git 对象构建，使用 Soot 4.5.0 和 Okio 1.6.0。分析调用深度为 1，四侧实际均到达 1。运行步骤见[代码导读](../../../work/m1/B-GUIDE.md)。

| 历史样本 | A 变更数 | A 语句对应数 | 旧 / 新方法图 | 旧 / 新受影响锚点 | 旧 / 新 CFG 处理器异常边 | 完整输出 |
|---|---:|---:|---:|---:|---:|---|
| 引入 | 179 | 3,824 | 221 / 216 | 453 / 433 | 738 / 745 | [program_analysis.json.gz](b-history/introduce/program_analysis.json.gz) |
| 修复 | 30 | 1,709 | 123 / 123 | 244 / 244 | 535 / 535 | [program_analysis.json.gz](b-history/fix/program_analysis.json.gz) |

两组总状态均为 `PARTIAL`。锚点数按每侧唯一编号统计，包含调用、显式逸出 throw 或方法异常出口。两个版本即使数量相等，调用目标、守卫或依赖证据也可能不同。处理器异常边按 `cfg_edges` 中的 `EXCEPTION` 统计，逸出方法的 `ESCAPE` 另行存放。

## 工件溯源

| 样本与侧 | 完整上游提交 | 本次 JAR 的 SHA-256 |
|---|---|---|
| 引入旧 | `00c9db7859ed4edac380b25c3be61afd9ece0e5d` | `6488bec7bb780b415bae9093d6f74ca693d343912a8ba5af8b45ee5a501e4a9a` |
| 引入新 | `3b44fa37675c1d68298283ae4b8b45cd5771888d` | `0803e171f738d923409b25cd45be3948d25af4cb5e29da654051024710764343` |
| 修复旧 | `c9ad163e92fe252f23b743d694f68967a29eae7c` | `5e08850b948743cb9ba7695e28abf693bee1e5b3bb45087b92b7e631fd9f515d` |
| 修复新 | `51e4e39842596ece3d0d2c327911a7702607cb3e` | `f911234986b99c8a85f3b01d12589a34e2aae15cc07731da11f8450f4a02b9dc` |

引入组当前归档的 JAR 哈希与 [A 的 Windows 构建记录](diff-mapping.md)一致。修复组归档记录的是原 Linux 工件。每侧用同批次的 JAR、构建清单、A 的 `change_set` 与 B 实测哈希核对工件溯源。

## 四处源码对照

| 样本与侧 | 切片锚点 | 同一方法内保留下来的未改重试开关 |
|---|---|---|
| 引入旧 | `HttpEngine.recover(IOException,Sink)` 第 379 行的 `close()` | 第 375 行 `client.getRetryOnConnectionFailure()` |
| 引入新 | 同重载第 357 行的 `close()` | 第 353 行的同一开关 |
| 修复旧 | `HttpEngine.recover(IOException,Sink)` 第 361 行的 `close()` | 第 357 行 `client.retryOnConnectionFailure()` |
| 修复新 | `HttpEngine.recover(IOException,boolean,Sink)` 第 361 行的 `close()` | 第 357 行的同一开关 |

修复新版可复查 `c28`。在 A 给出的第 319 行多个 Jimple 候选中，有一个条件能影响 `StreamAllocation.recover` 的返回。该返回沿匹配调用点进入 `HttpEngine.recover`，影响第 353 行的判断；第 357 行外层重试开关又控制第 361 行 `close()`。示例前向证据经过外部 getter 的 `UNKNOWN_CALL_SUMMARY`。后向切片列出该 getter 调用和条件跳转，外部方法体仍有解析范围限制。

引入组两侧使用 `okhttp-3.2.0-early.hooks`。原 3.2.0 表按 `RealCall.execute` 匹配，而这些提交上的入口类仍为 `okhttp3.Call`，`LIB_CALL` 因此落空；换表后该条在两侧均匹配 `Call.execute()Lokhttp3/Response;`，其余十条规则也均为 `STATIC_MATCH`。重跑核对了上表中的变更、语句对应、方法图、锚点及异常边数量。修复组旧侧使用 3.2.0 表，新侧使用 3.3.0 表。两侧均有 `RECOVER` 证据，新表缺少 `SA_RECOVER_DECISION` 的比较项仍留有诊断。

## 怎样读 PARTIAL

- 按本侧应尝试定位的记录计算，引入组旧侧 80/108、新侧 57/109，修复组旧侧 8/12、新侧 8/23。分母已排除本侧不适用的增删和注释。分子为取得至少一个 Jimple 候选的记录数，可汇报为定位覆盖率。
- **变更级与语句级是两个粒度，不可互相换算。** 上一条以一条 `change` 为统计单元，`A+B 联合复验` 表中的语句对应以一条语句对为统计单元（引入组 1138/3824、修复组 746/1709）。语句级分母包含无同侧字节码的测试代码（引入组 2635 条、修复组 924 条），因此该比率天然偏低；剔除后主代码为引入组 1138/1189、修复组 746/785。
- JAR 只包含三个主代码模块。源代码变更中的测试类等没有同侧字节码。引入组每侧各有 8 个请求类未进入 JAR，修复组每侧各有 2 个。相关类、未映射的位置和所属变更保留在报告中。
- 默认只展开所选类中的具体方法。外部 getter、开放虚分派、未解析调用、堆传播范围及深度截断均有诊断。实际取得的四侧方法图中，本次未出现 `GRAPH_UNAVAILABLE`。上述范围约束仍会扩大或缩小静态候选集合。
- 每份归档均保留可解释的空结果语义。受控用例中，Git 提交与工件一致、所有变更均已定位的纯计算方法可得到 `OK` 和空的 `affected_calls`。在行号缺失的用例中则为 `PARTIAL`，两侧 JAR 均对调时为 `FAILED`。

## 验证与复核

从仓库根目录运行：

```powershell
python work/m1/verify_b_evidence.py
python work/m1/review_anchor.py docs/evidence/m1/b-history/fix/program_analysis.json.gz --side new --exact-method 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;ZLokio/Sink;)Lokhttp3/internal/http/HttpEngine;' --line 361 --change c28
```

第一条命令对两组四侧进行检查，包括提交及声明哈希关联、图引用、每条前向证据的起点和终点、边连续性、调用返回配对、守卫的切片归属、hook 引用与四处指定的源码守卫。第二条命令把单个锚点的证据展开为带源码行的语句。需要独立重建时运行 `work/m1/run_b_history.ps1`，再将 `--root work/m1/out/b-history` 传给验证脚本。

在同一套工具中，A 的 9 项集成测试、B 的 6 项测试均通过。B 覆盖 A 的手写样例与重载、同一源码行多个候选、完整溯源下的空结果、错 JAR、不含行号、注释过滤、实际跨调用返回、受控外层守卫、异常处理、字段写入到被调用方法、深度截断、调用点匹配，以及阶段可对应和不可对应两类。另已用 Soot 原型读取发布版 3.2.0 的 `StreamAllocation.isRecoverable` 作为基线。

团队交叉审核时可由 A 从 Git diff 选定变更和同次 JAR，由 B 展开同一变更的前向证据及逐锚点守卫。双方审核与合并记录由实际参与者填写。

## A+B 联合复验

2026-12-01 在 Windows 上使用 Temurin JDK 17.0.21、Soot 4.5.0、Okio 1.6.0，以深度 1 运行现有脚本。脚本从四个本地 Git 对象构建带行号的 JAR，调用 `analyze_changes.py` 的 Git 模式生成 A 的 `change_set` 并接入 B。四侧核对了完整提交号、直接父提交、构建清单、实际 JAR 哈希和 Okio 哈希。四个本机 JAR 哈希与 [A 的本机构建记录](diff-mapping.md#构建和复跑)一致。两组新输出与版本化归档的 JSON 逐字段相同，差异仅在编译器版本与声明、实测 JAR 哈希。压缩结果沿用原归档，本次重建产物位于 `work/m1/out/b-history/`。

| 核对项 | 引入 `3b44fa37^ → 3b44fa37` | 修复 `51e4e398^ → 51e4e398` |
|---|---|---|
| Git 与 A | 12 个 Java 文件、179 条变更、3,824 条语句对应。用 Git 补丁核对变更位置，用两侧 `javap -p -s -l` 确认 `isRecoverable(IOException)` 的返回行由 L349 对应到 L326，旧侧另有 `RouteException` 重载。 | 5 个 Java 文件、30 条变更、1,709 条语句对应。用 Git 补丁及两侧 `javap` 核对 L336 的返回语句，JVM 描述符由 `(Ljava/io/IOException;)Z` 变为 `(Ljava/io/IOException;Z)Z`。两组均保留搬迁歧义诊断。 |
| B 的影响定位 | 旧 / 新侧 453 / 433 个锚点、738 / 745 条 CFG 处理器异常边。新侧 `c44` 的前向证据从 `Call.getResponse` L294 的接收者定义，经实参到形参依赖到达 `HttpEngine.recover` 内的 `close()`。 | 旧 / 新侧各 244 个锚点、535 条 CFG 处理器异常边。新侧 `c28` 展示 `StreamAllocation.recover` L319 的条件经返回值影响 `HttpEngine.recover`，再到 `close()`。 |
| `close()` 的逐锚点切片 | 旧 L379 / 新 L357 各自保留 L375 / L353 未改重试守卫，切片有 153 / 155 个节点。切片两端都在的 CFG 处理器异常边有 2 / 4 条。 | 两侧 L361 各自保留 L357 未改重试守卫，切片有 155 / 157 个节点。切片两端都在的 CFG 处理器异常边各 4 条。 |

每侧都在 Git 补丁中核对了重试开关行未变，语句映射保留了同一开关。在四个示例切片中，PDG 的 `DATA_LOCAL` 从重试 getter 的结果到守卫，`CONTROL` 从守卫到 `close()`。引入组从 `Call.getResponse`、修复组从 `RealCall.getResponse` 保留了异常路径的控制依赖。上述统计包括静态候选调用和异常出口。两组状态均为 `PARTIAL`，测试字节码缺失、未解析目标、同一行多候选、调用深度截断和 hook 缺项等边界可按归档诊断复查。

原验证脚本会接受无效的语句映射候选和切片节点。复验补上了源码到 Jimple 候选的逐项核对、切片节点与异常出口验证、前向证据调用深度和四个示例的异常边及守卫验证。B 的集成测试也改用仓库内的临时目录，解决受限 Windows 环境下系统临时目录无法初始化测试 Git 仓库的问题。

从仓库根目录复验本机工件与当前归档。只重建并发布引入组时，使用 `-Pair introduce -Offline -Archive`。如需独立批次目录，可用 `-OutputRoot` 指定绝对路径。

以下命令会重建快照。仅用已有快照复现三步校验（分析、归档比对、锚点展开），用 `./tools/m1-repro.ps1`；它把 JDK、PowerShell、Python 版本和各侧输入 JAR 的 SHA-256 写入日志抬头。最近一次运行的日志见 [repro-20261202.log](repro-20261202.log)，两组六步均为退出码 0。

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
