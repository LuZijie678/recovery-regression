# M2 A 部分独立验收与实机回放报告

- **日期**：2026-12-15
- **分支**：`m2/constraint-fault-solving`
- **路径基准**：仓库根目录（`recovery-regression/`）
- **对应契约**：[M2 分工计划](../../m2/M2-PLAN.md)、[M2 接口契约](../../m2/M2-CONTRACT.md)

## 1. 交付物与契约核验

1. **检查点 1 联调样例**（[work/m2/fixtures/runtime_states_min.json](../../../work/m2/fixtures/runtime_states_min.json) 与 [path_summaries_min.json](../../../work/m2/fixtures/path_summaries_min.json)）：通过 `schema_version=1` 契约校验，覆盖重试开关、代理/认证前提、请求方法、读超时、407/408/withhold、`unknown` 保守降级、`NO_CORRESPONDENCE` 与 `UNSUPPORTED` 降级枚举。
2. **扩展 `StageAgent` 白名单运行态采集**（[work/harness/instrumentation/](../../../work/harness/instrumentation/) 与 `work/harness/hooks/okhttp-{2.7.5,3.2.0,3.3.0}.states`）：按 `(logical, attempt, stage)` 采集有限白名单字段，使用单次运行内单调 `object_id`（`obj-1`, `obj-2`, ...），不序列化堆、不泄露地址、兼容原有 Harness 调用。
3. **故障模型与 Z3 跨版本联合求解**（[work/m2/solver/](../../../work/m2/solver/) 与 [work/m2/solve_paths.py](../../../work/m2/solve_paths.py)）：
   - 完整实现 M2 v1 表达式 AST 到 Z3 翻译（`BOOL`、`BV32`/`BV64` 溢出语义、`REF_NULLABLE`、`TYPE` 异常子类型闭包、`FINITE_STRING` 与保守 `unknown` 降级）。
   - 建模 `close_connection`、`withhold_response`（含 `delay_ms >= read_timeout_ms + 500` 时序约束）、`reply_status`（407/408/503）及预留 `truncate_response`，实现 `SameInjectionPoint` 与 `NO_CORRESPONDENCE` 诊断。
   - 显式分离 `JOINT_SMT` 与 `FALLBACK_ENUM`，分离 `PROTOCOL_CHALLENGE`（407）与 `NETWORK_FAULT` 记账。

## 2. 自动化测试结果

- **M2 A 部分测试套件**（`python -m unittest discover -s work/m2/tests -p 'test_*.py' -v`）：**18/18 通过**（含 `expr_z3` 5 项、故障模型与联合求解 10 项、实机 Harness 状态采集与回放 3 项）。
- **M1 冻结基线回归检查**（`work/m1/` 未做任何修改）：见最终回归核验。

## 3. 实机 Harness 状态采集与回放校准统计

> 本节保留 2026-12-15 的原始结果。表内 5 份 `test_goals_*.json` 使用早期格式，缺少 `target`、`unit`、`old_value`、`new_value`，无法直接通过 AB1 校验。当前复核请使用 [AB1 发布版记录](ab1-replay.json)与[历史提交回放记录](history-joint-smt-replay.json)。早期的失败率只描述对应批次。

所有回放均通过 `work/m2/solve_paths.py` 在真实 OkHttp 2.7.5 / 3.2.0 / 3.3.0 JAR 与 `FixedHttpServer` 上执行。

| 批次 | 版本对 | 采集状态产物 | 目标产物 | 总目标 | SAT | UNSAT | UNKNOWN | FALLBACK_ENUM | 407 / 网络故障 | 已回放 SAT | 求解成功但运行失败 | 失败比例 | 主要失败归因 |
|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| C1 实机闭环 | 2.7.5 → 3.2.0 | [runtime_states_c1_275_320.json](runtime_states_c1_275_320.json) | [test_goals_c1_275_320.json](test_goals_c1_275_320.json) | 15 | 3 | 1 | 1 | 10 | 3 / 11 | 3 | 1 | 33.33% | `MODEL_MISMATCH`（C1 驱动未配置代理，407 未触发代理认证分支） |
| C1 修复对闭环 | 3.2.0 → 3.3.0 | [runtime_states_c1_320_330.json](runtime_states_c1_320_330.json) | [test_goals_c1_320_330.json](test_goals_c1_320_330.json) | 15 | 3 | 1 | 1 | 10 | 3 / 11 | 3 | 2 | 66.67% | `MODEL_MISMATCH`（407 无代理；408 在 3.2.0/3.3.0 均重发故无差异） |
| C3 实机闭环 | 2.7.5 → 3.2.0 | [runtime_states_c3_275_320.json](runtime_states_c3_275_320.json) | [test_goals_c3_275_320.json](test_goals_c3_275_320.json) | 15 | 3 | 1 | 1 | 10 | 3 / 11 | 3 | 2 | 66.67% | `MODEL_MISMATCH`（C3 无 `L0` 连接池预热，withhold 未复现陈旧连接重试；407 无代理） |
| M1 历史引入提交 | `3b44fa37^ → 3b44fa37` | — | [test_goals_m1_introduce_fallback.json](test_goals_m1_introduce_fallback.json) | 14 | 0 | 0 | 0 | 14 | 4 / 10 | 0 | 0 | — | 待 B 侧 `extract_paths.py` 接入后切换为 `JOINT_SMT` |
| M1 历史修复提交 | `51e4e398^ → 51e4e398` | — | [test_goals_m1_fix_fallback.json](test_goals_m1_fix_fallback.json) | 14 | 0 | 0 | 0 | 14 | 4 / 10 | 0 | 0 | — | 待 B 侧 `extract_paths.py` 接入后切换为 `JOINT_SMT` |

## 4. 检查点 3 增量验收（2026-12-16：统计拆分、C2/C4 补齐与提交级历史 JAR 闭环）

1. **`NO_CORRESPONDENCE` 独立统计与透传**：`joint_solver.py` 已将无共同注入点记录从 `unsat_count` 拆分为 `no_correspondence_count`（`solver_status: "NOT_SOLVED"`、`no_correspondence: true`）；`solve_paths.py` 自动调用 B 侧 `extract_paths.py` 时完整透传 `--max-sends`、`--max-call-depth`、`--max-paths-per-anchor`、`--smt-timeout-ms`、`--model`、`--old-jar`/`--new-jar` 与 `--runtime-states`。
2. **C2 连接故障与 C4 407 代理驱动实机回放**（完整机器可读记录见 [checkpoint3-replay-matrix.json](checkpoint3-replay-matrix.json) 与 [runtime_states_c4_275_320.json](runtime_states_c4_275_320.json)）：
   - `C4`（`PROTOCOL_CHALLENGE`，407）：`2.7.5 → 3.2.0` 注入激活且跨版本差异命中（2.7.5 调用 `proxy` 认证器重试成功；3.2.0 复现误调 `origin` 认证器的真实回归）。
   - `C2`（`NETWORK_FAULT`，`during_connect`）：`2.7.5 → 3.2.0` 通过客户端 `CONNECT` + `RECOVER_EXCEPTION` 确认注入激活，两版均成功切换至备用路由（对照案例，`observed_diff_matched: false`）。
3. **两组真实 OkHttp 历史提交（`3b44fa37` / `51e4e398`）全自动 M1 → B → A → 提交级 JAR 实机回放闭环**（机器可读证据见 [history-joint-smt-replay.json](history-joint-smt-replay.json)）：
   - 使用 `C1CommitDriver` 与 `okhttp-history.states` 在提交级 JAR 上实机采集零缺失快照：[runtime_states_history_introduce.json](runtime_states_history_introduce.json) 与 [runtime_states_history_fix.json](runtime_states_history_fix.json)（与 M1 提交级 JAR SHA-256 精确匹配）。
   - 修复了 B 侧 `terms.py`（补齐 `SSLHandshakeException` / `SSLPeerUnverifiedException` / `CertificateException` 子类闭包）、`machine.py`（`null` 常量参数、`null` 向下转型与新建对象返回值）和 `extract_paths.py`（单路径 M2 可达性与 M1 静态切片截断留痕解耦），以及 A 侧 `withhold_response` 超时对齐与紧凑延迟收敛（对齐 `readTimeout=250ms` 后收敛至 `delay_ms=1000ms`）。
   - 直接从两组真实历史提交字节码经 `solve_paths.py → extract_paths.py` 自动求解出 **`JOINT_SMT` `SAT`** 并提交级 JAR 实机回放命中：
     - `introduce`（`00c9db7859 → 3b44fa3767`）：`sat=4, unsat=54, no_corresp=35140, unknown=0, fallback=0`；求解目标 `G22380`（`SEND_REQUEST differs: old=0 vs new=1`，`withhold_response`, `delay_ms=1000`），实机回放 `OLD=1 次请求 PASS` vs `NEW=2 次请求 FAIL`。
     - `fix`（`c9ad163e92 → 51e4e39842`）：`sat=4, unsat=151, no_corresp=50301, unknown=0, fallback=0`；求解目标 `G36034`（`SEND_REQUEST differs: old=1 vs new=0`，`withhold_response`, `delay_ms=1000`），实机回放 `OLD=2 次请求 FAIL` vs `NEW=1 次请求 PASS`。
4. **跨库盲测样本核验（OkHttp 3.14 / Apache HttpClient 5.1 / Apache HttpClient 4.5）**：
   - 修复了 `FALLBACK_ENUM` 跨锚点对全局去重与空阶段/`NO_CORRESPONDENCE` 过滤（`httpclient 4.5.11→4.5.12` 的重复枚举从 `23,820` 收敛至 `6` 条；阴性对照 `httpclient 4.5.8→4.5.9` 为 `0` 条），以及 `extract_paths.py` 自动识别 `.assets/work/jars/blind/` 依赖。
   - 在 **Apache HttpClient 5 (`5.1.2 → 5.1.3`)** 上提供中立库 I/O 模型 [httpclient5_connect_model.json](../../../work/m2/fixtures/httpclient5_connect_model.json) 与 [httpclient5_runtime_states.json](../../../work/m2/fixtures/httpclient5_runtime_states.json)，自动从字节码求解出 `ConnectExec#createTunnelToTarget` 的 `PROTOCOL_CHALLENGE (407)` 与 `NETWORK_FAULT (408/503)` `RESOURCE_RELEASE` 差异（`OLD`: `consume_response_entity + disconnect_endpoint` vs `NEW`: 仅 `disconnect_endpoint`，详见 [cross-library-httpclient5-sat.json](cross-library-httpclient5-sat.json)）。

## 5. 第一阶段 A 部分增量验收（2026-12-21：AB1 契约草案与 A1–A3 实机重跑）

对应 [M2 后续研发分工](../../m2/M2-NEXT-STEPS.md) 第一阶段 A 部分要求，完成结构化 `observed_difference`、按预测方向回放判定、按 `goal_id` 批次关联回填及 `solve_paths.py` 快照统一，并基于 B1–B4 主线基线完成全量测试与实机重跑：

1. **全量自动化测试复验**：
   - **M1 冻结基线**（`python -m unittest discover -s work/m1 -p 'test_*.py' -v`）：**53/53 通过**，`work/m1/` 未做任何改动。
   - **M2 全量测试**（`python -m unittest discover -s work/m2/tests -p 'test_*.py' -v`）：**81/81 通过**（含新增 [test_a_phase1_replay_and_snapshot.py](../../../work/m2/tests/test_a_phase1_replay_and_snapshot.py) 15 项与更新后的 [test_live_harness_m2.py](../../../work/m2/tests/test_live_harness_m2.py) 4 项实机测试）。
2. **发布版与对照矩阵重跑**（[checkpoint3-replay-matrix.json](checkpoint3-replay-matrix.json)）：
   - `C1_275_vs_320`（`RETRY_COUNT`, `total_sends: 1 → 2`）：`injection_activated=true`, `observed_diff_matched=true`, `no_observable_diff=false`。
   - `C1_320_vs_330`（`RETRY_COUNT`, `total_sends: 2 → 1`）：`injection_activated=true`, `observed_diff_matched=true`, `no_observable_diff=false`。
   - `C1_320_vs_330_reversed_control`（反向预测 `1 → 2` 对照实测 `2 → 1`）：`injection_activated=true`, `observed_diff_matched=false`, `failure_reason="DIRECTION_MISMATCH"`。
   - `C2_275_vs_320`（备用路由对照）：`injection_activated=true`, `no_observable_diff=true`, `observed_diff_matched=false`, `failure_reason="MODEL_MISMATCH"`。
   - `C3_275_vs_320`（408，`RETRY_COUNT`, `total_sends: 1 → 2`）：`injection_activated=true`, `observed_diff_matched=true`。
   - `C4_407_275_vs_320`（407，`AUTHENTICATOR_CHOICE`, `["proxy"] → ["origin"]`）：`injection_activated=true`, `observed_diff_matched=true`。
3. **两组 OkHttp 历史提交重跑与 `goal_id` 回填验证**（[history-joint-smt-replay.json](history-joint-smt-replay.json)，`max_paths_per_anchor=8`，关闭降级枚举，按代表计划去重执行 1 条）：
   - `introduce_3b44fa37`（`00c9db7859 → 3b44fa3767`）：`total=34,158`、`sat=4`、`unsat=54`、`no_corresp=34,100`、`unknown=0`、`fallback=0`；`observed_difference` 为 `RETRY_COUNT / additional_sends: 0 → 1`（`attempt=1` 换算服务端请求 `1 → 2`）；仅执行代表目标 `G21678` 并按 `goal_id` 回填，`sat_executed_count=1`、`sat_unexecuted_count=3`、`sat_execution_failed_count=0`、`sat_execution_failed_rate=0.0`。
   - `fix_51e4e398`（`c9ad163e92 → 51e4e39842`）：`total=50,252`、`sat=4`、`unsat=151`、`no_corresp=50,097`、`unknown=0`、`fallback=0`；`observed_difference` 为 `RETRY_COUNT / additional_sends: 1 → 0`（换算服务端请求 `2 → 1`）；仅执行代表目标 `G35838` 并按 `goal_id` 回填，`sat_executed_count=1`、`sat_unexecuted_count=3`、`sat_execution_failed_count=0`、`sat_execution_failed_rate=0.0`。
4. **快照传递与一致性核验（A3）**：`solve_paths.py` 已统一仅传 `--capture-case`（自动落盘 `runtime_states.captured.json`）、`--capture-case + --capture-out` 与 `--runtime-states` 三种模式的快照文件传递，拒绝同时指定两种来源，并校验版本 `commit_sha`、JAR `sha256` 及 `runtime_states_sha256`。



