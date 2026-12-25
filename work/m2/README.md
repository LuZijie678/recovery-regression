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

B 侧符号执行模块位于 `work/m2/src/cn/wu/m2/sym/`、`work/m2/symexec/` 与 `work/m2/extract_paths.py`。`solve_paths.py --program-analysis ...` 会调用提取器生成 `path_summaries.generated.json`，再执行联合求解。

## 常用命令（从仓库根目录执行）

运行 M2 全部自动化测试。AB1 的 95 项测试包含 14 项[契约测试](tests/test_ab1_contract.py)，B5–B8 增加 16 项[路径与异常测试](tests/test_b_phase2.py)，A4 增加 14 项[配对测试](tests/test_a4_pairing.py)，A5 增加 15 项[采样与状态绑定测试](tests/test_a5_capture.py)，AB2 增加 18 项[响应与资源测试](tests/test_ab2.py)，共 158 项。先按项目说明准备 JDK、依赖和 Z3，并构建 Harness，避免实机用例被跳过。两组历史提交的独立回放见 [B 侧复验说明](B-GUIDE.md#phase2)。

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

## AB2 Apache HttpClient 5

[AB2 复验报告](../../docs/evidence/m2/ab2.md)记录 5.1.2 和 5.1.3 的四轮对照。常规测试复核已归档的 407 样例。重新构建客户端、采集状态并实测三种状态码，使用独立的 [verify_ab2.py](tests/verify_ab2.py)，它会调用现有的路径提取、联合求解和结果回填入口。

先准备 JDK 17、Python、Z3 和 M1 / Harness 依赖，在仓库根目录执行。设置 `JAVA_HOME` 和 `RECOVERY_ASSETS`，后者指向含 `work/m1/tools/lib` 与 `work/harness/lib` 的资产根目录。

```powershell
pwsh -NoProfile -File tools/m1.ps1 -Action Build
python work/m2/hc5/prepare.py --base work/m2/out/ab2-input --fetch
python work/m2/tests/verify_ab2.py --base work/m2/out/ab2-input --out work/m2/out/ab2
```

如果已有 M1 的 `work/m1/out/b1213` 与 `.assets/work/jars/blind`，可用下面这条命令替换第二条。将变量设为保存 M1 产物的仓库根目录。工具只读取源目录，复制两版 JAR、清单、M1 图和依赖，并校验哈希。两种准备方式请选择不同的空输出目录，压缩文件可能有不同时间戳。

```powershell
python work/m2/hc5/prepare.py --base work/m2/out/ab2-input --from-m1 "$M1Repo"
```

核对 `ab2.json` 的 `live.cases` 和 `live.summary`。每轮目录中的 `events/`、`path_summaries.generated.json`、`verified_goals.json.gz` 分别保存原始回放、路径摘要及带判定的目标。独立的 403 仅用于采样，另有关闭连接和停用 Agent 的对照。代理只绑定本机回环地址，不连接外部服务器。

## A5 运行态采样

改动 [Agent](../harness/instrumentation/src/cn/wu/agent/StageAgent.java) 后先在仓库根目录执行 `python work/harness/python/build.py`。历史 C1 使用[采样白名单](../harness/hooks/okhttp-history.states)和[分方法的采样上下文](fixtures/okhttp_history_model.json)。正常 200 和单独 408 对照分别保存。[复验报告](../../docs/evidence/m2/a5-capture.md)提供命令和计数口径，[核对脚本](tests/verify_a5.py)检查旧、新快照、两条 B5 路径、计划键及代表目标回放。

## A4 路径配对

`solve_paths.py` 默认在同批输入内复用相同的动作比较、注入点对齐和确定的求解结果。查看 `test_goals.json` 顶层 `pairing` 了解实际计算量。查看 `summary.no_correspondence_by_reason` 区分缺少注入点和边界冲突，再按目标的 `old_path_id` 与 `new_path_id` 回查原始路径。[A4 复验记录](../../docs/evidence/m2/a4-pairing.md)列出两组样本、配对实例及[对照脚本](tests/verify_a4.py)的运行方法。

## AB1

在仓库根目录复跑 [AB1 契约](../../docs/m2/M2-CONTRACT.md)的发布版验收。已构建 Harness 时可跳过第一条命令。

```powershell
python work/harness/python/build.py
python work/m2/tests/verify_ab1.py --out work/m2/out/ab1-replay.json
```

预期退出码为 0，末行含 `3 fixture goals, 6 controls, passed=True`。脚本使用配套的模拟路径和模拟快照求解，随后用真实 OkHttp JAR 分别回放 C1 读超时、C3 状态码 408 和 C4 代理认证。手工对照单列，涵盖修复方向、反向预测、C2 无差异和三个错误字段。对照目标被正确拒绝也属于测试通过。

[归档样例](../../docs/evidence/m2/ab1-replay.json)的 `inputs` 和 `test_goals` 给出输入路径、摘要、路径对、故障计划及真实观测。`release_jar_sha256` 记录实机 JAR，`manual_controls` 不参与求解统计。

如需采集真实快照，需让路径提取和采集使用相同版本、相同 JAR。`path_summaries_min.json` 内的 `fixture-old-275` 等是占位值，直接与 `--capture-case` 组合会触发 `STATE_IDENTITY_MISMATCH`。单独复验真实状态采集可运行以下命令。

```powershell
python -m unittest discover -s work/m2/tests -p 'test_live_harness_m2.py' -v
```

## M1 历史输入

使用与分析文件匹配的历史 JAR 和已采集快照。下例中的路径变量指向同一批次的实物，参考[历史提交回放记录](../../docs/evidence/m2/history-joint-smt-replay.json)核对版本与预算。

```powershell
python work/m2/solve_paths.py `
  --program-analysis $analysis --old-jar $oldJar --new-jar $newJar `
  --runtime-states $snapshot --model work/m2/fixtures/okhttp_history_model.json `
  --max-paths-per-anchor 8 --no-fallback-enum `
  --out work/m2/out/history/test_goals.json
```
