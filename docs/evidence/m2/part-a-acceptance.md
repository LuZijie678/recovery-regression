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

所有回放均通过 `work/m2/solve_paths.py` 在真实 OkHttp 2.7.5 / 3.2.0 / 3.3.0 JAR 与 `FixedHttpServer` 上执行。

| 批次 | 版本对 | 采集状态产物 | 目标产物 | 总目标 | SAT | UNSAT | UNKNOWN | FALLBACK_ENUM | 407 / 网络故障 | 已回放 SAT | 求解成功但运行失败 | 失败比例 | 主要失败归因 |
|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| C1 实机闭环 | 2.7.5 → 3.2.0 | [runtime_states_c1_275_320.json](runtime_states_c1_275_320.json) | [test_goals_c1_275_320.json](test_goals_c1_275_320.json) | 15 | 3 | 1 | 1 | 10 | 3 / 11 | 3 | 1 | 33.33% | `MODEL_MISMATCH`（C1 驱动未配置代理，407 未触发代理认证分支） |
| C1 修复对闭环 | 3.2.0 → 3.3.0 | [runtime_states_c1_320_330.json](runtime_states_c1_320_330.json) | [test_goals_c1_320_330.json](test_goals_c1_320_330.json) | 15 | 3 | 1 | 1 | 10 | 3 / 11 | 3 | 2 | 66.67% | `MODEL_MISMATCH`（407 无代理；408 在 3.2.0/3.3.0 均重发故无差异） |
| C3 实机闭环 | 2.7.5 → 3.2.0 | [runtime_states_c3_275_320.json](runtime_states_c3_275_320.json) | [test_goals_c3_275_320.json](test_goals_c3_275_320.json) | 15 | 3 | 1 | 1 | 10 | 3 / 11 | 3 | 2 | 66.67% | `MODEL_MISMATCH`（C3 无 `L0` 连接池预热，withhold 未复现陈旧连接重试；407 无代理） |
| M1 历史引入提交 | `3b44fa37^ → 3b44fa37` | — | [test_goals_m1_introduce_fallback.json](test_goals_m1_introduce_fallback.json) | 14 | 0 | 0 | 0 | 14 | 4 / 10 | 0 | 0 | — | 待 B 侧 `extract_paths.py` 接入后切换为 `JOINT_SMT` |
| M1 历史修复提交 | `51e4e398^ → 51e4e398` | — | [test_goals_m1_fix_fallback.json](test_goals_m1_fix_fallback.json) | 14 | 0 | 0 | 0 | 14 | 4 / 10 | 0 | 0 | — | 待 B 侧 `extract_paths.py` 接入后切换为 `JOINT_SMT` |

## 4. 下一步联调说明（与 B 对接检查点 3）

- B 侧完成 `work/m2/src/cn/wu/m2/sym/` 与 `work/m2/extract_paths.py` 后，直接运行 `python work/m2/solve_paths.py --program-analysis <M1_JSON> ...` 即可自动串联 B 侧真实 `path_summaries.json` 与 A 侧联合求解、实机回放与统计归档，无需修改 A 侧入口。
