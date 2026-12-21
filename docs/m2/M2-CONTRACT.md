# M2 接口契约草案

本草案供 A、B 联调评审，对应[M2 分工](M2-PLAN.md)与[算法方案 v4 §5](../ALGORITHM-IMPLEMENTATION-v4.md#5-m2符号执行约束求解和故障注入)。所有交换文件采用 UTF-8 JSON，初始 `schema_version` 为 `1`，路径字段均使用仓库相对路径或运行期参数名，不写入本机绝对路径。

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

---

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
| `old_version`、`new_version` | 与上游一致，并附 `path_summaries_sha256`、`runtime_states_sha256`。 |
| `bounds` | 联合求解界限（含 `smt_timeout_ms`）。 |
| `goals[]` | 求解或受控降级枚举生成的测试目标列表，见下表。 |
| `summary` | 汇总统计：总目标对数、`SAT` 数、`UNSAT` 数、`UNKNOWN`/`TIMEOUT` 数、`FALLBACK_ENUM` 数；按 `PROTOCOL_CHALLENGE`（407）与 `NETWORK_FAULT` 分项统计；以及已执行回放后的 `sat_execution_failed_count` 与 `sat_execution_failed_rate`（“求解成功但运行失败”比例）及失败归因计数。 |
| `diagnostics[]` | `NO_CORRESPONDENCE`、故障模型缺失、求解超时、回放注入未激活等诊断。 |

每条 `goals[]` 包含：

| 字段 | 内容 |
|---|---|
| `goal_id` | 唯一目标 ID。 |
| `old_path_id`、`new_path_id` | 对应的旧/新路径 ID（新增/删除单侧目标允许对侧为 `null` 并注明原因）。 |
| `observed_difference` | 预期可观察差异的结构化定义：含 `category`（如 `RETRY_COUNT`、`AUTHENTICATOR_CHOICE`、`EXCEPTION_PROPAGATION`、`RESOURCE_RELEASE`、`RETURN_VALUE_DIFF`、`FALLBACK_SLICE_PROBE`）、`target`（观察对象，如 `server_requests`、`authenticator`、`client_exception`、`resource_op`、`return_value`）、`unit`（计量单位，如 `additional_sends`、`total_sends`、`authenticator_sequence`、`exception_types`）、`old_value`、`new_value` 与可读 `description`。回放缺少该类别对应的观测证据时不得计为命中，须标 `INSUFFICIENT_OBSERVATION`。 |
| `solver_status` | `"SAT"`、`"UNSAT"`、`"UNKNOWN"`、`"TIMEOUT"` 或 `"NOT_SOLVED"`。其中 `NOT_SOLVED` 用于两类未进入联合求解的目标：① `generation_source == "JOINT_SMT"` 且 `no_correspondence == true`（双侧无共同注入点，区别于约束冲突的 `UNSAT`）；② `generation_source == "FALLBACK_ENUM"`（切片级降级枚举）。 |
| `generation_source` | `"JOINT_SMT"` 或 `"FALLBACK_ENUM"`。 |
| `fault_category` | `"PROTOCOL_CHALLENGE"`（如 407）或 `"NETWORK_FAULT"`（如连接关闭、扣留响应、截断响应、408/503）。 |
| `shared_inputs` | 求解出的可控输入参数赋值（如超时值、请求方法、代理开关等；仅限驱动可控参数）。 |
| `setup_hints[]` | 复用已有测试前置操作的提示（如代理配置、自定义认证器、重试开关）。 |
| `injection_point` | 跨版本对齐坐标：`{"logical": "...", "attempt": 1, "boundary": "..."}`；无法对齐时为 `null` 并记 `NO_CORRESPONDENCE`。 |
| `fault_plan` | 可直接交给 `work/harness/fault-server` 执行的故障配置：支持 `close_connection`、`withhold_response`、`reply_status`（含 `status`、`headers`、`subsequent_response`），预留 `truncate_response`（含 `bytes_before_cut`），以及 `max_activations`（MVP 默认 `1`）。 |
| `verification` | 可选（回放校验后按 `goal_id` 回填）：`executed`、`injection_activated`（及 `old_injection_activated` / `new_injection_activated`）、`observed_diff_matched`、`no_observable_diff`、`failure_reason`（`INJECTION_NOT_ACTIVATED`、`DIRECTION_MISMATCH`、`MODEL_MISMATCH`、`INSUFFICIENT_OBSERVATION`、`ENV_ERROR`、`NO_EXECUTABLE_FAULT_PLAN`）。 |

### `observed_difference` 类别与回放判定口径

| `category` | `target` | `unit` | `old_value` / `new_value` 示例 | 回放判定与缺少观测证据处理 |
|---|---|---|---|---|
| `RETRY_COUNT` | `server_requests` | `additional_sends`（恢复路径新增发送数，总请求数按 `attempt + value` 换算）或 `total_sends`（整条逻辑请求总发送数） | `0` → `1`（换算总请求 `1 → 2`）或 `1` → `2` | 核对目标 `logical` 的服务端总请求数及变化方向；反向预测判 `DIRECTION_MISMATCH`，无差异判 `MODEL_MISMATCH`，缺服务端请求记录判 `INSUFFICIENT_OBSERVATION`。 |
| `AUTHENTICATOR_CHOICE` | `authenticator` | `authenticator_sequence` | `["proxy"]` → `["origin"]` | 核对 `AUTH_CALLED` 序列及方向；仅请求次数不同不足以确认，两侧均无 `AUTH_CALLED` 记录判 `INSUFFICIENT_OBSERVATION`。 |
| `EXCEPTION_PROPAGATION` | `client_exception` | `exception_types` | `["java.net.SocketTimeoutException"]` → `[]` | 核对客户端异常逃逸方向；缺少客户端结果或异常观测判 `INSUFFICIENT_OBSERVATION`。 |
| `RESOURCE_RELEASE` | `resource_op` | `resource_actions` | `["close_socket"]` → `["return_to_pool"]` | Harness 尚未采集对应底层资源事件时不得以其他事件替代，一律判 `INSUFFICIENT_OBSERVATION`。 |
| `RETURN_VALUE_DIFF` | `return_value` | `value` | `{"status": 408}` → `{"status": 200}` | 仅在回放观测到对应返回值/状态时判定；缺少对应观测判 `INSUFFICIENT_OBSERVATION`。 |
| `FALLBACK_SLICE_PROBE` | `observable_behavior` | `unpredicted_probe` | `null` → `null` | 降级枚举无预测方向，仅记录外部可观察行为（不含仅内部决策事件差异），且不计入 `SAT` 执行分母。 |

---

## 4. 故障模型与物理操作约定（MVP）

| `fault_type` | `fault_category` | 允许触发边界 `boundary` | 建模典型结果 `z_i`（需经校准验证） |
|---|---|---|---|
| `close_connection` | `NETWORK_FAULT` | `during_connect`、`after_request_body_read`、`during_response_body` | `IOException` / `EOFException` / `SocketException`（连接异常关闭） |
| `withhold_response` | `NETWORK_FAULT` | `after_request_body_read` | `SocketTimeoutException`（需满足延迟 > 客户端读超时） |
| `reply_status` | `407` 为 `PROTOCOL_CHALLENGE`；`408`/`503` 为 `NETWORK_FAULT` | `request_received` / `after_request_body_read` | 对应 HTTP 状态码与响应头（如 `Proxy-Authenticate`） |
| `truncate_response`（预留） | `NETWORK_FAULT` | `during_response_body` | 响应体读取中途 `EOFException` / `ProtocolException` |

故障模型 $R_i$ 仅提供候选结果集合，`SAT` 不代表真实运行必然触发，必须经 Harness 实际执行核验并记录校验结果。
