# M2 接口契约

本契约对应[M2 分工](M2-PLAN.md)与[算法方案 v4 §5](../ALGORITHM-IMPLEMENTATION-v4.md#5-m2符号执行约束求解和故障注入)。所有交换文件采用 UTF-8 JSON，`schema_version` 保持为 `1`。路径字段使用仓库相对路径或运行期参数名。

2026-12-22 的 AB1 修订集中在第 3 节，已由 A、B 双方在提交 [`85a7c32`](https://github.com/LuZijie678/recovery-regression/commit/85a7c321d3dc7b32af107709bbc9bd03c48de260) 上按[复跑命令](../../work/m2/README.md#ab1)核对[发布版实测记录](../evidence/m2/ab1-replay.json)后联合确认定稿。

M2 包含三份契约文件：

1. **A 交给 B 的 `runtime_states.json`**：按需采集的运行态有限字段与基本类型快照；
2. **B 交给 A 的 `path_summaries.json`**：单版本有界符号执行产出的锚点级路径条件与可观察行为摘要；
3. **A 交给下游（M3/M4/M5 与 Harness）的 `test_goals.json`**：跨版本联合求解得到的测试目标、可执行故障配置与回放校准统计。

---

## 1. A 交给 B 的 `runtime_states.json`

对应 v4 §5.4。用于在旧/新版本各自执行正常前置操作后，向 B 提供切片所需的有限对象字段与基本类型值，避免求解器对连接池、路由或客户端配置随意赋值。

| 字段 | 内容 |
|---|---|
| `schema_version` | 整数 `1`。 |
| `source` | `"AGENT_CAPTURE"`（真实插桩采集）或 `"MOCK_FIXTURE"`（检查点 1 联调样例）。 |
| `old_version`、`new_version` | 与 M1 `program_analysis` 一致的版本标识（`commit_sha`、`jar_sha256`）。 |
| `seed_test_id` | 产出本次前置状态的测试或驱动标识。 |
| `states[]` | 按版本侧与采样点组织的有限状态记录，见下表。 |
| `diagnostics[]` | `code`、`message`、涉及版本侧与采样点；缺失字段、hook 未命中或采集失败必须留痕。 |

每条 `states[]` 记录包含：

| 字段 | 内容 |
|---|---|
| `side` | `"OLD"` 或 `"NEW"`。 |
| `logical`、`attempt`、`stage` | 与 Harness 对齐的逻辑请求 ID、尝试序号及规范阶段名（如 `CONNECT`、`SEND_REQ`、`READ_RESP`、`RECOVER`、`FOLLOWUP`）。 |
| `capture_location` | 采样点所在的类二进制名、方法名与 JVM 描述符。 |
| `bindings[]` | 有限变量/字段快照列表：每项含 `origin`（如 `"THIS_FIELD"`、`"ARG_FIELD"`、`"STATIC_FIELD"`）、`owner_class`、`field_name`、`jvm_type`、`value_kind`（`BOOL`、`INT`、`LONG`、`NULL`、`NON_NULL_REF`、`STRING_CONST`、`RUNTIME_TYPE`、`UNKNOWN`）、`value` 及可选单次运行内 `object_id`。 |

约束：
- 对象仅保留单次运行内 `object_id`，跨版本通过 `(logical, attempt, stage)` 与数据来源对应，不得比较对象内存地址或假定不同版本同名字段语义等价。
- 异常发生后的字段更新由 B 的符号执行继续推演，不得把故障前快照直接当作 `catch` 入口状态。

### A5 采样来源与使用范围

- `AGENT_CAPTURE` 只接收对应运行和版本的 Agent 事件。实际采集位置包含 `class_name`、`method_name` 和 `descriptor`。按版本侧、逻辑请求、尝试序号、阶段和采集位置选取快照，再核对字段来源及所属类。两个版本分别读取各自的值。
- 采样序号是非负整数。历史 C1 中 `getResponse` 入口在首次发送前，记录为 `LIB_CALL / 0`。可执行注入点仍从 1 开始。不得在 L0 与 L1 之间、不同尝试之间或相同阶段的两个方法之间借用同名字段。
- `ARG_FIELD` 以 `@parameter0`、`@parameter1` 等保留参数位置，`THIS_FIELD` 相对当前接收者解析。参数及其字段按本次观测的 `STATE` 处理。B 的 `field_path` 表示字段路径，带坐标的 `origin` 对应已写入路径条件的状态，不再由 A 二次匹配。
- 正常运行的 `FOLLOWUP / userResponse.code` 带可选标记 `observation_only: true`。B 保留 `STATE_OBSERVATION_ONLY`，不将 200 写入假设故障的路径条件。独立 408 对照单独存放。
- 字段本身为空用 `NULL`，经空父对象读取子字段用 `UNKNOWN` 并记录 `FIELD_CAPTURE_UNKNOWN`。未经过方法用 `STATE_LOCATION_UNOBSERVED`，字段缺失或重复用 `STATE_MISSING` 或 `STATE_AMBIGUOUS`。跨侧缺失和来源变化分别记录为 `STATE_SIDE_MISSING`、`STATE_SOURCE_CHANGED`。详见[采样实例](../evidence/m2/a5-capture.md)。

---

### AB2 的 HttpClient 5 采样

每个 JVM 只发一条 L1 CONNECT。A 在 `ConnectExec.createTunnelToTarget` 的调用期间记录 `CONNECT / 1`。入口参数用 `ARG_FIELD`，字段用 `THIS_FIELD` 或 `STATIC_FIELD`，方法返回值用 `METHOD_RETURN`。每项通过 `source_event` 对应方法内的原始事件。重复读取的同一字段需要对象和标量一致。未调用的 `keepAlive` 记录为 `STATE_LOCATION_UNOBSERVED`，不能借用另一侧的值。

独立的 403 采样只确定本场景的参数、引用类型和配置。B 将 `exchangeId` 视为库内部状态。故障状态码由本次响应的 `FAULT_OUTCOME` 表示。首读、再次读取和代理挑战判断都必须指向同一个响应，实体的消费状态只在当前路径内生效。没有证据支持第二次 CONNECT 时停止展开。

## 2. B 交给 A 的 `path_summaries.json`

对应 v4 §5.2。B 消费 M1 冻结的 `program_analysis.json`、对应 JAR 及可选 `runtime_states.json`，在独立 Soot 模块中提取类型化 Jimple 语义并执行有界符号执行，按旧/新两侧产出锚点级局部路径摘要。

| 字段 | 内容 |
|---|---|
| `schema_version` | 整数 `1`。 |
| `old_version`、`new_version` | 与 M1 输入保持一致，并附 `m1_analysis_sha256` 以便追溯。 |
| `bounds` | 本次实际使用的展开界限：`max_sends`（默认 `3`）、`max_call_depth`（默认 `4`）、`max_paths_per_anchor`（默认 `200`）、`smt_timeout_ms`（默认 `2000`）。 |
| `sides` | 包含 `old` 与 `new` 两个对象，各自列出 `anchors[]`。 |
| `diagnostics[]` | 顶层与锚点级诊断，包括 `BOUND_CUTOFF`、`UNKNOWN_CALL`、`UNSUPPORTED_EXPR`、`M1_INCOMPLETE_PROPAGATED`、`RETRY_CANDIDATE_REJECTED` 等。 |

每个 `anchors[]` 对应 M1 `affected_calls` 中的一个受影响锚点（或异常出口）：

| 字段 | 内容 |
|---|---|
| `anchor_id` | 与 M1 `program_analysis` 一致的锚点标识及所在方法/Jimple 节点引用。 |
| `related_change_ids[]` | 关联的 M1 `change_id` 列表。 |
| `stage_candidates[]` | 经核验的阶段与注入边界候选；消费 M1 无 hook `RETRY` 候选前须核实请求身份与重试条件，误报标为拒绝并记入诊断。 |
| `exploration_status` | `"COMPLETE"`、`"PARTIAL_BOUNDED"`、`"UNSUPPORTED"` 或 `"FAILED"`。 |
| `paths[]` | 到达该锚点或经由该锚点完成的局部符号路径列表。 |

每条 `paths[]` 包含：

| 字段 | 内容 |
|---|---|
| `path_id` | 本侧唯一路径 ID。 |
| `feasibility` | 单版本预检状态：`"FEASIBLE"`、`"INFEASIBLE"`、`"UNKNOWN"`、`"TIMEOUT"`。 |
| `symbols[]` | 路径中出现的符号变量声明：`name`、`role`（`"INPUT"` 共享可控输入 `u`、`"STATE"` 版本运行态 `s`、`"FAULT_OUTCOME"` 故障派生结果 `z`、`"INTERNAL"`）、`sort`（`"BOOL"`、`"BV32"`、`"BV64"`、`"REF_NULLABLE"`、`"TYPE"`、`"FINITE_STRING"`）及数据来源 `origin`。 |
| `path_condition[]` | 结构化约束表达式列表（合取语义），采用统一 JSON AST，避免下游解析原始 Jimple 文本。 |
| `observed_effects[]` | 路径上的可观察行为摘要，如 `SEND_REQUEST`（含尝试次序/目标/头特征）、`CALL_AUTHENTICATOR`（普通/代理）、`THROW_ESCAPE`（异常类型）、`RESOURCE_OP`（关闭 socket / 归还连接池 / 丢弃连接）及 `RETURN_VALUE`。 |
| `injection_hooks[]` | 路径经过的可注入阶段点：`(stage, boundary_candidates, fault_outcome_symbol)`。 |
| `cutoffs[]` | 该路径上发生的截断或未支持操作列表（如 `CALL_DEPTH_LIMIT`、`LOOP_UNROLL_LIMIT`、`UNINTERPRETED_CALL`、`M1_DEPTH_CUTOFF`）。 |

### 路径条件表达式 AST（v1 有限子集）

节点统一使用 `{"op": "...", ...}` 形式：
- 常量与变量：`{"op": "const", "sort": "BV32", "value": 407}`、`{"op": "var", "name": "z_status"}`、`{"op": "null"}`。
- 逻辑运算：`and`、`or`、`not`、`implies`（字段 `args: [...]`）。
- 比较与位向量算术：`eq`、`ne`、`slt`、`sle`、`sgt`、`sge`、`bvadd`、`bvsub`、`bvmul`、`bvand`、`bvor`、`bvxor`（字段 `sort`、`left`、`right`）。
- 类型与空值：`is_null`、`instanceof`（字段 `arg`、`type_name`）。
- 受限未知占位：`{"op": "unknown", "reason": "...", "site": "..."}`（下游求解时不得当作可自由满足的未解释布尔变量，须按保守/未知处理）。

### 读取 M1 冻结产物的约定

- 读取 M1 `guard_details` 时，仅把 `direct_labels` 明确的直接控制守卫作为锚点必经极性参考；切片中来自参数、接收者或被调方法的守卫由路径执行按 CFG 自然收集，不得强制全部合取。
- 遇到 M1 标记的 `DEPTH_CUTOFF_SUMMARY`、`CALL_TARGET_INCOMPLETE` 或 `HEAP_SCOPE_LIMIT` 时，B 须在相应路径的 `cutoffs[]` 中留痕并防止误判为完全探索。

---

## 3. A 交给下游的 `test_goals.json`

对应 v4 §5.3、§5.5 与 §9。A 读取 `path_summaries.json` 与 `runtime_states.json`，结合故障模型 $R_i(s_i, F, z_i)$ 与 `SameInjectionPoint` 约束调用 Z3 联合求解：

$$PC_0(u, s_0, z_0) \land PC_1(u, s_1, z_1) \land \text{DifferentObservedBehavior}(\pi_0, \pi_1) \land R_0(s_0, F, z_0) \land R_1(s_1, F, z_1) \land \text{SameInjectionPoint}$$

并输出可供 M3/M4/M5 与 Harness 消费的测试目标及校准统计。

| 字段 | 内容 |
|---|---|
| `schema_version` | 整数 `1`。 |
| `old_version`、`new_version` | 与上游一致。`path_summaries_sha256` 和 `runtime_states_sha256` 是同级字段，按 [sha256_json](../../work/m2/solver/contracts.py) 对解析后的输入求摘要。 |
| `bounds` | 联合求解界限（含 `smt_timeout_ms`）。 |
| `goals[]` | 求解或受控降级枚举生成的测试目标列表，见下表。 |
| `pairing` | A4 路径求解批次新增。记录候选路径对、实际动作比较、注入点对齐检查和求解复用次数。旧版结果和纯 M1 降级批次可省略。 |
| `summary` | 汇总统计：总目标对数、`SAT` 数、`UNSAT` 数、`UNKNOWN`/`TIMEOUT` 数、`FALLBACK_ENUM` 数；按 `PROTOCOL_CHALLENGE`（407）与 `NETWORK_FAULT` 分项统计；以及已执行回放后的 `sat_execution_failed_count` 与 `sat_execution_failed_rate`（“求解成功但运行失败”比例）及失败归因计数。 |
| `diagnostics[]` | `NO_CORRESPONDENCE`、故障模型缺失、求解超时、回放注入未激活等诊断。 |

每条 `goals[]` 包含：

| 字段 | 内容 |
|---|---|
| `goal_id` | 唯一目标 ID。 |
| `old_path_id`、`new_path_id` | 对应的旧/新路径 ID（新增/删除单侧目标允许对侧为 `null` 并注明原因）。 |
| `no_correspondence_reason` | A4 生成的未对齐目标使用，值与该路径对的 `NO_CORRESPONDENCE` 诊断中 `reason` 一致。已对齐目标与降级探测不填写。 |
| `observed_difference` | 每条目标必须给出 `category`、`target`、`unit`、`old_value` 和 `new_value`。`logical` 可省略，按下文确定。`description` 供人阅读，判定只使用结构化字段。 |
| `solver_status` | 可取 `SAT`、`UNSAT`、`UNKNOWN`、`TIMEOUT` 或 `NOT_SOLVED`。后者仅适用于无共同注入点和降级枚举，见下表。 |
| `generation_source` | `"JOINT_SMT"` 或 `"FALLBACK_ENUM"`。 |
| `fault_category` | `"PROTOCOL_CHALLENGE"`（如 407）或 `"NETWORK_FAULT"`（如连接关闭、扣留响应、截断响应、408/503）。 |
| `shared_inputs` | 求解出的可控输入参数赋值（如超时值、请求方法、代理开关等；仅限驱动可控参数）。 |
| `setup_hints[]` | 复用已有测试前置操作的提示（如代理配置、自定义认证器、重试开关）。 |
| `injection_point` | 跨版本对齐坐标：`{"logical": "...", "attempt": 1, "boundary": "..."}`；无法对齐时为 `null` 并记 `NO_CORRESPONDENCE`。 |
| `fault_plan` | 可直接交给 `work/harness/fault-server` 执行的故障配置：支持 `close_connection`、`withhold_response`、`reply_status`（含 `status`、`headers`、`subsequent_response`），预留 `truncate_response`（含 `bytes_before_cut`），以及 `max_activations`（MVP 默认 `1`）。 |
| `verification` | 可选（回放校验后按 `goal_id` 回填）：`executed`、`injection_activated`（及 `old_injection_activated` / `new_injection_activated`）、`observed_diff_matched`、`no_observable_diff`、`failure_reason`（`INJECTION_NOT_ACTIVATED`、`DIRECTION_MISMATCH`、`MODEL_MISMATCH`、`INSUFFICIENT_OBSERVATION`、`ENV_ERROR`、`NO_EXECUTABLE_FAULT_PLAN`）。 |

### `observed_difference` 类别与回放判定口径

同一目标的故障注入与观测使用同一个逻辑请求。可执行目标的 `injection_point.logical` 必须是非空字符串，`attempt` 是从 1 开始的整数。省略 `observed_difference.logical` 时沿用注入点编号，显式给出时必须完全相同。不得把预热请求 L0 或其他请求的记录计入 L1。没有共同注入点的候选可以保留预测，但无法执行回放。

类别限定观察对象、单位和取值类型。计数只接受非负整数，布尔值和数字字符串均无效。认证器、异常和资源操作使用字符串数组，空数组表示预测该侧没有对应事件。降级探测必须明确提供两个 `null`。

| `category` | `target` | `unit` | `old_value` / `new_value` 示例 | 回放判定与缺少观测证据处理 |
|---|---|---|---|---|
| `RETRY_COUNT` | `server_requests` | `additional_sends`（恢复路径新增发送数，总请求数按 `attempt + value` 换算）或 `total_sends`（整条逻辑请求总发送数） | `0` → `1`（换算总请求 `1 → 2`）或 `1` → `2` | 核对目标 `logical` 的服务端总请求数及变化方向；反向预测判 `DIRECTION_MISMATCH`，无差异判 `MODEL_MISMATCH`，缺服务端请求记录判 `INSUFFICIENT_OBSERVATION`。 |
| `AUTHENTICATOR_CHOICE` | `authenticator` | `authenticator_sequence` | `["proxy"]` → `["origin"]` | 按顺序核对 `AUTH_CALLED`。预期认证的一侧缺少调用记录或调用详情时，判 `INSUFFICIENT_OBSERVATION`。请求次数不能代替认证证据。 |
| `EXCEPTION_PROPAGATION` | `client_exception` | `exception_types` | `["java.net.SocketTimeoutException"]` → `[]` | 核对客户端异常逃逸方向；缺少客户端结果或异常观测判 `INSUFFICIENT_OBSERVATION`。 |
| `RESOURCE_RELEASE` | `resource_op` | `resource_actions` | `["consume_response_entity"]` → `["disconnect_endpoint"]` | AB2 逐侧核对完成的动作及顺序。缺少对应底层资源证据时判 `INSUFFICIENT_OBSERVATION`。 |
| `RETURN_VALUE_DIFF` | `return_value` | `value` | `[{"status": 408}]` → `[{"status": 200}]` | 当前回放缺少与符号返回值对齐的观测，记 `INSUFFICIENT_OBSERVATION`。 |
| `OBSERVED_EFFECT_DIFF` | `observed_effects` | `effect_count` | `1` → `2` | 自定义效果只供诊断。缺少对应实机事件时记 `INSUFFICIENT_OBSERVATION`。 |
| `FALLBACK_SLICE_PROBE` | `observable_behavior` | `unpredicted_probe` | `null` → `null` | 降级枚举无预测方向，仅记录外部可观察行为（不含仅内部决策事件差异），且不计入 `SAT` 执行分母。 |

### AB2 资源动作的观测范围

只在 `HC5_CONNECT` 场景启用[资源事件检查](../../work/m2/hc5/trace.py)。将目标方法内已经完成的实体消费和显式断开依次写入 `resource_actions`，重复操作保留次数。若两侧都抛出异常且两侧的资源动作均显式标为 `instrumented`，动作序列存在差异时优先比较资源操作。其他模型沿用原有优先级。

核对运行编号、请求、尝试、代理响应、响应对象、实体、底层流和端点。外层丢弃、连接管理器释放和代理端观察到的关闭独立记录，不能替代方法内操作。两侧顺序及方向完全相符才命中。反向记 `DIRECTION_MISMATCH`，已观测序列不符记 `MODEL_MISMATCH`，事件或身份链不完整记 `INSUFFICIENT_OBSERVATION`。详见[真实 407 样例](../evidence/m2/ab2-sample.json)。

### AB1 判定顺序与反例

1. [文件校验](../../work/m2/solver/contracts.py)拒绝缺字段、类别与对象或单位不匹配、逻辑请求冲突的目标。无法确定注入坐标或缺少故障计划时，回放返回 `NO_EXECUTABLE_FAULT_PLAN`，`executed=false`。
2. [发布版与历史 JAR 回放](../../work/m2/solver/harness_verifier.py)先检查环境和双侧激活。任一侧故障未激活时返回 `INJECTION_NOT_ACTIVATED`。两侧已激活后，即使直接调用回放接口，也要再次检查预测。预测字段错误记 `MODEL_MISMATCH`，`comparison.reason=invalid_observed_difference`，并列出 `comparison.errors`。
3. 缺少必要观测时记 `INSUFFICIENT_OBSERVATION`，`observed_diff_matched=false`，`no_observable_diff=null`。例如仅有连接故障事件时，缺失的服务端请求记录无法证明发送数为零。
4. 证据齐全时核对旧值、新值及方向。读超时发生在 L1/1，新增重发 `0 → 1` 对应总请求 `1 → 2`。反向记 `DIRECTION_MISMATCH`，同向但次数不符记 `MODEL_MISMATCH`。C2 双侧都切换至备用路由时，故障已激活且外部无差异，预测 `1 → 2` 的目标仍未命中。

### 求解状态与回放统计

| 情况 | `generation_source` | `solver_status` | 处理方式 |
|---|---|---|---|
| `NO_CORRESPONDENCE` | `JOINT_SMT` | `NOT_SOLVED` | `no_correspondence=true`，注入点和计划为空，保留路径对以便追查 |
| 约束冲突或单侧已证不可行 | `JOINT_SMT` | `UNSAT` | 不生成可执行计划，不计为无共同注入点 |
| 切片降级枚举 | `FALLBACK_ENUM` | `NOT_SOLVED` | 只允许 `FALLBACK_SLICE_PROBE`，可以有计划，不得设置 `no_correspondence=true` |

按批次和 `goal_id` 回填。失败率的分母只包含实际执行的 SAT 目标，分母为零时返回 `null`。未执行的同计划目标、手工对照和降级探测均不进入该分母。对照见[AB1 实测记录](../evidence/m2/ab1-replay.json)的 `manual_controls`。

### A4 配对与未对齐原因

先排除动作相同的候选。若任一侧已证不可行，沿用 UNSAT。其他候选在发送预算内寻找相同的逻辑请求、尝试序号及物理边界。多 hook 时只要存在有效组合，就保留全部匹配点。否则按能匹配到的最深一步记录一个原因。

| `no_correspondence_reason` | 含义 |
|---|---|
| `BOTH_NO_HOOK` / `OLD_NO_HOOK` / `NEW_NO_HOOK` | 双侧都缺、仅旧侧缺、仅新侧缺注入点 |
| `INVALID_COORDINATE` / `ATTEMPT_OUT_OF_BOUNDS` | 缺少合法坐标或尝试序号超出 1 至 `max_sends` |
| `LOGICAL_MISMATCH` / `ATTEMPT_MISMATCH` | 没有共同逻辑请求，或有共同请求但尝试序号不同 |
| `NO_BOUNDARY` / `BOUNDARY_MISMATCH` | 已对齐请求与序号，但缺少可用边界，或双方边界均存在且没有交集 |

兼容旧数据时，省略 `logical` 或 `attempt` 分别沿用 L1 和 1，显式空白请求、布尔序号和越界值不能用默认值补齐。省略 `boundary_candidates` 时使用阶段默认值，显式空列表表示无可用边界。

`summary.no_correspondence_by_reason` 按原始未对齐目标计数，各项总和等于 `no_correspondence_count`。重算旧版目标时，缺少原因的记录单列为 `UNSPECIFIED`。批次级 `pairing.aligned_pairs = pairing.solver_runs + pairing.solver_cache_hits`，其中一次求解任务可能尝试多种故障并产生多条目标。复用后每条目标仍保留各自的路径 ID、目标 ID 和回放状态。具体口径与样例见 [A4 报告](../evidence/m2/a4-pairing.md)。

---

## 4. 故障模型与物理操作约定（MVP）

| `fault_type` | `fault_category` | 允许触发边界 `boundary` | 建模典型结果 `z_i`（需经校准验证） |
|---|---|---|---|
| `close_connection` | `NETWORK_FAULT` | `during_connect`、`after_request_body_read`、`during_response_body` | `IOException` / `EOFException` / `SocketException`（连接异常关闭） |
| `withhold_response` | `NETWORK_FAULT` | `after_request_body_read` | `SocketTimeoutException`（需满足延迟 > 客户端读超时） |
| `reply_status` | `407` 为 `PROTOCOL_CHALLENGE`；`408`/`503` 为 `NETWORK_FAULT` | `request_received` / `after_request_body_read` | 对应 HTTP 状态码与响应头（如 `Proxy-Authenticate`） |
| `truncate_response`（预留） | `NETWORK_FAULT` | `during_response_body` | 响应体读取中途 `EOFException` / `ProtocolException` |

故障模型 $R_i$ 仅提供候选结果集合，`SAT` 不代表真实运行必然触发，必须经 Harness 实际执行核验并记录校验结果。
