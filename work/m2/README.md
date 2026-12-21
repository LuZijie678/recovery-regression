# M2 模块说明（A 部分：运行态采样、故障模型、Z3 联合求解与回放验收）

本目录对应 [M2 两人分工](../../docs/m2/M2-PLAN.md) 与 [M2 接口契约](../../docs/m2/M2-CONTRACT.md)。M2 在独立目录 `work/m2/` 中开发，不改动已冻结的 `work/m1/`（`m1-freeze-20261213`）。

## 目录结构（A 维护范围）

| 路径 | 职责 |
|---|---|
| `work/m2/solve_paths.py` | M2 最终入口：串联运行态采样、B 侧 `extract_paths.py`（或已有 `path_summaries.json` / M1 降级枚举）、Z3 联合求解与 Harness 回放校验；统一 A/B 快照传递（`--capture-case` 与 `--runtime-states` 互斥）并校验版本、JAR 哈希与快照摘要。 |
| `work/m2/solver/contracts.py` | `schema_version=1` 契约校验（含结构化 `observed_difference` 与 `verification` 失败归因）、默认界限（`DEFAULT_BOUNDS`）、SHA-256 与相对路径工具。 |
| `work/m2/solver/expr_z3.py` | M2 v1 有限 Java 子集 AST 到 Z3 翻译器（`BOOL`、`BV32`/`BV64` 溢出语义、`REF_NULLABLE`、`TYPE` 异常子类型闭包、`FINITE_STRING` 与保守 `unknown` 降级）。 |
| `work/m2/solver/fault_model.py` | 三类核心物理故障关系 $R_i(s_i, F, z_i)$（`close_connection`、`withhold_response`、`reply_status` 407/408/503）及预留 `truncate_response`、`SameInjectionPoint` 对齐、407 与网络故障分项、以及 `FixedHttpServer` 计划渲染。 |
| `work/m2/solver/joint_solver.py` | Z3 跨版本联合求解（`PC_0 ∧ PC_1 ∧ DifferentObservedBehavior ∧ R_0 ∧ R_1 ∧ SameInjectionPoint`）、单侧状态接地、切片级受控降级枚举（`FALLBACK_ENUM`）与汇总统计（含 `sat_unexecuted_count`、`executed_goal_ids`、`failure_attribution_goal_ids`）。 |
| `work/m2/solver/state_capture.py` | 驱动扩展后的 `StageAgent`（`work/harness/instrumentation/`）与 `.states` 白名单，采集真实 `AGENT_CAPTURE` 版 `runtime_states.json`。 |
| `work/m2/solver/harness_verifier.py` | 将 `test_goals.json` 中的 `fault_plan` 转为 `FixedHttpServer` 计划在发布版或提交级 JAR 上执行实机回放，按预测类别与方向校验差异，并通过 `backfill_verifications` 按 `goal_id` 回填 `verification` 及重算汇总。 |
| `work/m2/fixtures/` | 检查点 1 最小联调样例：`runtime_states_min.json`（`MOCK_FIXTURE`）与 `path_summaries_min.json`。 |
| `work/m2/tests/` | 自动化单元测试与实机 Harness 集成测试。 |

B 侧符号执行模块预留位置为 `work/m2/src/cn/wu/m2/sym/` 与 `work/m2/extract_paths.py`。当 `work/m2/extract_paths.py` 就绪后，`solve_paths.py --program-analysis ...` 会自动调用它生成 `path_summaries.json` 再执行联合求解。

## 常用命令（从仓库根目录执行）

运行 M2 全部自动化测试（含 B 侧符号执行、A 侧方向回放/回填/快照一致性及实机 Harness 状态采集与回放，共 81 项）：

```powershell
python -m unittest discover -s work/m2/tests -p 'test_*.py' -v
```

使用检查点 1 样例运行联合求解：

```powershell
python work/m2/solve_paths.py `
  --path-summaries work/m2/fixtures/path_summaries_min.json `
  --runtime-states work/m2/fixtures/runtime_states_min.json `
  --out work/m2/out/test_goals_fixture.json
```

实机采集 `AGENT_CAPTURE` 运行态并执行 Harness 回放校准（例如 OkHttp 2.7.5 → 3.2.0 的 C1 案例）：

```powershell
python work/m2/solve_paths.py `
  --path-summaries work/m2/fixtures/path_summaries_min.json `
  --capture-case C1 --old-version 2.7.5 --new-version 3.2.0 `
  --capture-out work/m2/out/runtime_states_c1.json `
  --verify-case C1 `
  --out work/m2/out/test_goals_c1_verified.json
```

直接消费 M1 冻结归档（B 侧 `extract_paths.py` 未接入时自动走切片级 `FALLBACK_ENUM` 并传播截断诊断）：

```powershell
python work/m2/solve_paths.py `
  --program-analysis docs/evidence/m1/b-history/introduce/program_analysis.json.gz `
  --out work/m2/out/test_goals_introduce_fallback.json
```
