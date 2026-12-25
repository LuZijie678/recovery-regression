# M2 后续研发分工与联合验收清单

更新于 2026-12-25 · AB1 联合复核基线 [`85a7c32`](https://github.com/LuZijie678/recovery-regression/commit/85a7c321d3dc7b32af107709bbc9bd03c48de260) · 当前处于[原计划](M2-PLAN.md)的检查点 3，尚未冻结。

**第一阶段（B1–B4、A1–A3、AB1）已全部完成并经 A、B 双方联合复核确认，进入第二阶段。** AB1 增加 14 项回归测试，双方在同一提交 [`85a7c32`](https://github.com/LuZijie678/recovery-regression/commit/85a7c321d3dc7b32af107709bbc9bd03c48de260) 上复跑 M1 53/53、M2 95/95 与实机对照全部通过，无跳过。两组历史提交的代表目标分别复现了 1 → 2 和 2 → 1 次请求。

| 谁先做 | 下一步 | 交给搭档的材料 |
|---|---|---|
| A | 固定第二阶段待验收提交，复跑采样、求解和故障回放 | [A4 配对](../evidence/m2/a4-pairing.md) · [A5 采样](../evidence/m2/a5-capture.md) · [AB2 实测](../evidence/m2/ab2.md) |
| B | 在同一提交上核对路径、注入点和资源操作顺序 | [B5–B8 对照](../evidence/m2/b-phase2.md) · [缺口表](../evidence/m2/b-phase2-gaps.csv) · [AB2 样例](../evidence/m2/ab2-sample.json) |

**维护方式**　以下分工为本轮建议。任务完成后勾选对应条目，在行末附提交、测试或验收记录链接。双方在同一提交上复核后，再更新文末的联合验收记录。

## 第一阶段 · 修正语义与回放判定（P0）

### 已合入主线

- [x] **B1 · B**　区分局部发送次数和逻辑请求的尝试序号。首次故障保留在 L1/1，恢复后预测的重发为 L1/2。仅构造对象不计作发送。见 [OkHttp 历史模型](../../work/m2/fixtures/okhttp_history_model.json)。
- [x] **B2 · B**　仅在响应对象、读取方法和注入坐标一致时复用状态码符号。无法确认同一性时保守截断。见 [符号执行器](../../work/m2/symexec/machine.py)。
- [x] **B3 · B**　分开记录 M1 静态范围限制与 M2 局部可行性。锚点可为 `PARTIAL_BOUNDED`，其中一条路径仍可在当前模型内为 `FEASIBLE`。见 [路径提取器](../../work/m2/extract_paths.py)。
- [x] **B4 · B**　新增 [23 项回归测试](../../work/m2/tests/test_b_path_semantics.py)，覆盖重发序号、响应身份、截断传播及联合求解。该版本地复验通过 M1 53/53、M2 66/66。

- [x] **A1 · A｜按预测方向验证回放**　已修改 [harness_verifier.py](../../work/m2/solver/harness_verifier.py) 的发布版和提交级 JAR 两个入口，统一复用 `evaluate_replay_verification` 核对双侧激活、观察对象、差异类别与变化方向；反向预测（`DIRECTION_MISMATCH`）、仅内部事件不同、缺少必要观测（`INSUFFICIENT_OBSERVATION`）、单侧未激活均不计为命中。见 [阶段一 A 侧回归测试](../../work/m2/tests/test_a_phase1_replay_and_snapshot.py)、[实机回放测试](../../work/m2/tests/test_live_harness_m2.py) 与 [回放矩阵](../evidence/m2/checkpoint3-replay-matrix.json)。
- [x] **A2 · A｜关联求解目标与回放结果**　已在 [harness_verifier.py](../../work/m2/solver/harness_verifier.py) 实现 `backfill_verifications` / `select_representative_goal_ids` / `verify_test_goals_on_jars`，按 `goal_id` 回填并通过 [joint_solver.py](../../work/m2/solver/joint_solver.py) 重算汇总（含 `sat_unexecuted_count`、`executed_goal_ids`、`failure_attribution_goal_ids`）。两组历史提交重跑验证“4 条 SAT、仅执行 1 条代表目标（`G21678` / `G35838`）”，已执行数为 1、其余 3 条保持未执行。见 [历史提交回放记录](../evidence/m2/history-joint-smt-replay.json) 与 [阶段一 A 侧回归测试](../../work/m2/tests/test_a_phase1_replay_and_snapshot.py)。
- [x] **A3 · A｜让提取器和求解器使用同一份快照**　已修正 [solve_paths.py](../../work/m2/solve_paths.py) 的快照解析与一致性校验，覆盖仅传 `--capture-case`（自动落盘 `runtime_states.captured.json`）、同时传 `--capture-out`、读取已有 `--runtime-states` 三种用法；拒绝同时指定 `--capture-case` 与 `--runtime-states`，并核对版本、JAR 哈希与快照摘要。见 [阶段一 A 侧回归测试](../../work/m2/tests/test_a_phase1_replay_and_snapshot.py)。本地复验通过 M1 53/53、M2 81/81。

### AB1 联合复核

- [x] **AB1 · A + B｜统一可观察差异的定义**　[契约第 3 节](M2-CONTRACT.md)已定稿字段组合、请求身份、缺证处理，以及 `NO_CORRESPONDENCE`、`UNSAT` 和 `FALLBACK_ENUM` 的区别。[文件校验](../../work/m2/solver/contracts.py)与[真实回放](../../work/m2/solver/harness_verifier.py)共用规则。A、B 双方已于 2026-12-22 在同一提交 [`85a7c32`](https://github.com/LuZijie678/recovery-regression/commit/85a7c321d3dc7b32af107709bbc9bd03c48de260) 上独立核对下表、[14 项契约反例](../../work/m2/tests/test_ab1_contract.py)、[AB1 实测记录](../evidence/m2/ab1-replay.json)（与本地复跑逐项一致，`3 fixture goals, 6 controls, passed=True`）及[历史提交 8 条 SAT 目标](../evidence/m2/history-joint-smt-replay.json)（零校验错误），复验 M1 53/53、M2 95/95 全部通过后确认定稿。

| 场景 | 预期 | 回放应如何判定 |
|---|---|---|
| 读超时后新增重发 | 同一逻辑请求已发送 1 次，恢复路径的新增发送数由 0 变为 1 | 服务端总请求数应由 1 变为 2。若预测反向，即使两版有差异也应判未命中 |
| 407 代理认证 | 旧版调用代理认证器，新版调用普通认证器 | 对照 `proxy → origin`，仅请求次数不同不足以确认认证器选择 |
| C2 备用路由对照 | 两版遇到连接故障后都切换到备用路由并成功 | 同时记录“故障已激活”和“两版无差异”。对照符合预期，若求解目标预测有差异则该目标未命中 |

**2026-12-22 本地复验**　按[发布版复跑命令](../../work/m2/README.md#ab1)生成[实测记录](../evidence/m2/ab1-replay.json)。配套样例求出的 3 条目标全部命中，6 条手工对照符合预期。将重发的 `target`、`unit`、`logical` 逐项改错时，校验均拒绝，双侧激活的回放均记 `MODEL_MISMATCH`。手工对照不参与 SAT 统计。

**历史提交复验**　[引入组与修复组](../evidence/m2/history-joint-smt-replay.json)各有 4 条 SAT，各执行 1 条代表目标，`G21678` 与 `G35838` 均命中，其余 6 条未执行。本地 JDK 17 与归档 JDK 21 的 JAR 哈希不同，使用与各自 JAR 匹配的分析文件和快照。两组源提交、源码树、求解统计及回放方向一致。

**阶段完成条件**　AB1 有双方认可的样例，A1–A3 有可重复运行的正反例，任一已执行目标都能追溯到输入快照、路径对、故障计划和真实观测。

## 第二阶段 · 提升符号执行与联合求解能力（P1）

### 排查起点

下表来自 B1–B4 修正后的本地复验。使用与 M1 分析匹配的 JDK 17 构建及重新采集的运行状态，关闭降级枚举。每锚点最多 8 条路径，发送上限 3，调用深度 4，单次 SMT 超时 2 秒。仓库[早期历史记录](../evidence/m2/history-joint-smt-replay.json)保留原批次，目标编号和总数可能不同。

| OkHttp 版本对 | 单侧 UNKNOWN 记录合计 | 无共同注入点的目标记录 | 联合 SAT | 代表计划实测 L1 请求次数 |
|---|---:|---:|---:|---|
| 引入 `3b44fa37^ → 3b44fa37` | 788 | 34,100 | 4 | 1 → 2 |
| 修复 `51e4e398^ → 51e4e398` | 522 | 50,097 | 4 | 2 → 1 |

两组均在首次请求体读完后扣留响应 1,000 毫秒。每组 4 条 SAT 共享同一故障计划，实际各回放 1 条。两组都符合预期方向。路径可重复出现在多个锚点，不能把 8 条 SAT 计为 8 个独立回归。

- **给 B 的线索**　按每条路径末尾的 `unknown.reason` 分组，1,310 条记录中，参数未绑定 `UNBOUND_PARAMETER` 有 821 条，状态缺失 `STATE_MISSING` 有 471 条，未知调用 `UNKNOWN_CALL` 有 18 条。这是每条记录的首个报告原因，同一路径仍可能受到多项限制。
- **给 A 的线索**　84,197 条 `NO_CORRESPONDENCE` 中，73,133 条两侧都没有注入点，4,895 条仅旧侧有，6,169 条仅新侧有。先检查候选配对和注入点来源，再评估是否需要提高展开上限。

### 分工与交付

**B 侧本地结果**　固定快照和预算，单侧 UNKNOWN 从 1,310 条降至 1,286 条，按根方法和来源去重后缺口由 411 项增至 417 项。新增 15 条局部可行记录，两个版本对各保留 1 个有效计划，均已实机命中。详见[四轮对照及路径编号](../evidence/m2/b-phase2.json)。

**A4 本地结果**　沿用 B8 的两组输入。84,781 对未对齐候选中，两侧都没有注入点 74,166 对，仅旧侧缺失 5,893 对，仅新侧缺失 4,722 对，物理边界冲突 0 对。132 对已对齐候选实际构建 33 次联合求解任务，复用 99 次。全部 84,913 条目标的原有求解字段逐条一致。8 条 SAT 均保留，各组代表计划命中。

**A5 本地结果**　正常采样从每组 4 条快照增至 16 条。两组的状态缺失来源由 A4 的 155 项降到 104 项，单侧 UNKNOWN 由 1,286 条降到 1,282 条。原有两组计划各实测 1 条，L1 请求总数分别为 1 → 2 和 2 → 1。另用 408 单独核对修复组的两个 URL。待双方在同一提交上复核。

- [x] **B5 · B｜分析 UNKNOWN**　按根方法、参数或字段来源去重。从引入组 `old-480-1`（`Call.getResponse`）和 `old-3239-1`（`AbstractSource.endOfInput`）两个样例入手，区分驱动可控输入、真实状态和内部未知量。交付高频缺口表及最小复现路径。见[缺口表](../evidence/m2/b-phase2-gaps.csv)及[最小路径](../evidence/m2/b-phase2.md#b5)。
- [x] **B6 · B｜扩充关键方法摘要**　根据 B5 选择有证据支持的调用，补充输入限制、返回值、副作用与异常分支。每项附正反例，未建模调用仍显式标为未知。见[历史模型](../../work/m2/fixtures/okhttp_history_model.json)及[摘要依据](../evidence/m2/b-phase2.md#b6)。
- [x] **B7 · B｜核实故障注入点**　检查路径的 `injection_hooks` 与请求身份、尝试序号和物理边界的对应关系。无 hook 的重试候选需要守卫和真实请求轨迹佐证。见[坐标与轨迹检查](../../work/m2/symexec/hooks.py)及[回放记录](../evidence/m2/b-phase2.md#b7)。
- [x] **B8 · B｜复核异常后的状态**　覆盖异常表匹配、调用栈回退及故障后字段更新。用故障前后取值不同的样例验证 catch 分支读取更新后的状态。见[专项测试](../../work/m2/tests/test_b_phase2.py)及[异常样例](../evidence/m2/b-phase2.md#b8)。
- [x] **A4 · A｜优化路径配对与去重**　对无注入点和边界不匹配的候选分项统计。减少重复比较，保留未对齐原因和原路径 ID。以同批输入确认有效 SAT 计划没有丢失。见[配对报告](../evidence/m2/a4-pairing.md)、[对照数据](../evidence/m2/a4-pairing.json)与[14 项专项回归](../../work/m2/tests/test_a4_pairing.py)。
- [x] **A5 · A｜补充运行态采样**　按 B5 补采入口参数、响应、URL 和流状态，按版本侧、请求、尝试、阶段、方法和字段来源核对。缺失、歧义、签名变化及仅供观察的状态码均保留诊断。见[复验报告](../evidence/m2/a5-capture.md)、[三组数据](../evidence/m2/a5-capture.json)与[15 项专项回归](../../work/m2/tests/test_a5_capture.py)。
- [x] **AB2 · A + B｜Apache HttpClient 5 扩展验证**　已完成 5.1.2 → 5.1.3 的本地采样与双版本回放，核对了响应身份、实体消费和端点释放。见[复验报告](../evidence/m2/ab2.md)、[四轮数据](../evidence/m2/ab2.json)及[18 项专项回归](../../work/m2/tests/test_ab2.py)。

**AB2 本地结果**　用无凭据的本机代理拒绝 CONNECT。原[模拟状态基线](../evidence/m2/cross-library-httpclient5-sat.json)有 3,150 条 SAT，6 条代表目标均激活、均未命中。实测校正后有 1,994 条 SAT，按状态码和注入边界选出的 6 条全部命中，另 1,988 条未执行。旧版提前关闭响应流，新版读完后显式断开端点，两版最终都释放了连接。第二阶段各项已完成本地验证，联合验收与冻结仍待双方确认。

**阶段完成条件**　使用相同样本、模型版本和预算对照每次单项改动，列出唯一缺口、未知路径记录、有效故障计划和回放结果的变化。模型本身发生变化时记录前后版本。任何新增可行路径都应能说明新增了哪项证据。

## 第三阶段 · 联合验收与冻结

- [ ] **A + B｜固定复验条件**　记录代码提交、JDK 与依赖版本、JAR 和输入文件哈希、故障模型、展开预算及复跑命令。保持 [M1 冻结基线](../STATUS.md) 的源码和测试不变。
- [ ] **A + B｜回归与样本复跑**　运行 M1、M2 全部测试，记录通过、失败和跳过数。复跑 C1 读超时、C2 备用路由、C3 状态码 408 和两组历史提交。另列 C4 的 407 代理认证结果。参照[既有回放矩阵](../evidence/m2/checkpoint3-replay-matrix.json)。
- [ ] **A｜归档统计**　将联合报告与可复算的 JSON 存到 [docs/evidence/m2](../evidence/m2/)。分别统计 `JOINT_SMT` 与 `FALLBACK_ENUM`、407 协议挑战与网络故障。列出目标数、去重计划数、SAT、UNSAT、UNKNOWN、TIMEOUT、无共同注入点、已执行、已激活、命中及失败归因。
- [ ] **B｜独立复核**　从报告反查路径条件、符号来源、截断原因、故障坐标及实际方向。抽查正例与反例，逐项复核“求解成功但运行失败”的目标。
- [ ] **A + B｜确认冻结**　双方审核同一版报告，记录已知限制和遗留事项。确认通过后更新[项目进度](../STATUS.md)、[文档索引](../README.md)及 [M2 运行说明](../../work/m2/README.md)，记录冻结提交或标签。

**失败率口径**　以已实际执行的 SAT 目标为分母。已执行的 SAT 目标中，至少一侧故障未激活或实际差异与预测不符的目标计入分子，每个目标只计一次。未执行的目标单列，分母为 0 时填 `null`。单独列出环境错误、观测不足等原因，保留每类对应的目标 ID。

### 联合验收记录

| 复核方 | 待验收提交 | 报告或证据链接 | 结论及遗留项 | 日期 |
|---|---|---|---|---|
| A | 待填 | 待填 | 待复核 | — |
| B | 待填 | 待填 | 待复核 | — |
