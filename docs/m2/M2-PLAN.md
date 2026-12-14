# M2 两人分工

M2 对应[算法方案 v4 §5](../ALGORITHM-IMPLEMENTATION-v4.md#5-m2符号执行约束求解和故障注入)与[§10 第 4 步](../ALGORITHM-IMPLEMENTATION-v4.md#10-建议开发目录与验收顺序)。交付物是可衔接 M1 冻结产物与 Harness 运行环境的 `solve_paths`，产出新旧路径条件、使可观察行为不同的可控输入与可执行故障配置，并在受控回放中统计“求解成功但运行失败”的比例。

M2 在独立目录 `work/m2/` 中开发，不改动已冻结的 `work/m1/`（`m1-freeze-20261213`）。

| 负责人 | 主责 | 具体交付 | 建议分支 |
|---|---|---|---|
| A | 运行态采样、故障模型、Z3 联合求解与回放验收 | 起草最小 `runtime_states` 联调样例；扩展 `work/harness/instrumentation/` 的 `StageAgent` 实现白名单字段/基本类型按需采集；建模三类核心故障关系 $R_i(s_i, F, z_i)$ 与 `SameInjectionPoint`；实现 Z3 跨版本联合求解（含带来源标记的切片级降级枚举）并产出 `test_goals` 与可执行 `FaultPlan`；负责最终入口 `solve_paths`、端到端回放验证与验收统计。 | `m2/constraint-fault-solving` |
| B | 有界符号执行与单版本路径摘要提取 | 基于独立 Soot 模块消费 M1 `program_analysis`（及对应 JAR）提取类型化 Jimple 语义；实现有限 Java 子集（布尔、32/64 位整数 `BitVec`、局部赋值、有限异常表、已建模字段与少量纯函数）的有界符号执行器；支持导入运行态状态快照并做单版本可行性预检；产出锚点级结构化 `path_summaries` 及最小联调样例。 | `m2/symbolic-paths` |

A 主要维护 `work/m2/solver/`、`work/m2/solve_paths.py` 及 `work/harness/instrumentation/` 的状态采样扩展；B 主要维护 `work/m2/src/cn/wu/m2/sym/` 及 `work/m2/extract_paths.py`。A 负责最终入口、回放验收与集成说明，B 负责符号执行子入口与核心语义单元测试。两人共同评审[接口契约](M2-CONTRACT.md)的变更。

## MVP 范围与默认界限

- **有限 Java 子集**：布尔运算、Java `int`/`long`（默认分别使用 32/64 位 `BitVec` 保持溢出语义）、局部赋值、异常表匹配与 `instanceof` 类型判断、已建模字段、少量纯函数及有限常量集合内的字符串/数组。反射、复杂并发与未知库调用显式标为 `UNKNOWN` 或 `UNSUPPORTED`，不以未解释函数的 `SAT` 替代可达性证明。
- **目标故障类型**：首轮覆盖 `close_connection`、`withhold_response`、`reply_status`（407/408/503）三类核心物理操作，契约预留 `truncate_response` 扩展位。`407` 协议挑战在统计中与网络故障分开记账。
- **降级枚举**：缺少精确故障模型时，允许降级为当前切片范围内的受控故障枚举，但必须在结果中标明 `generation_source: "FALLBACK_ENUM"`，不得把枚举收益混计入联合求解。
- **先导展开界限**：默认沿用 v4 §5.3 起步值（最多 3 次发送、调用深度 4、每目标 200 条局部路径、每次 SMT 2 秒），所有界限写入输出元数据并在正式实验前冻结。超界、`UNKNOWN`、超时均不代表安全。
- **验收样本**：OkHttp 已知三案例（C1/C2/C3，用于闭环调试与回放验证）以及 M1 已归档的两组 OkHttp 历史提交（`3b44fa37^ → 3b44fa37` 与 `51e4e398^ → 51e4e398`）。

## 联调顺序

| 检查点 | A | B | 完成条件 |
|---|---|---|---|
| 1. 接口对齐 | 起草最小 `runtime_states.json` 样例（`MOCK_FIXTURE`，覆盖重试开关、代理/认证前提与请求属性）；搭建 Z3 联合求解骨架。 | 起草最小 `path_summaries.json` 样例（覆盖布尔/整数守卫、异常边、可观察效应与 `UNKNOWN` 诊断）；搭建独立 Soot Jimple 语义提取骨架。 | 双方确认 [M2-CONTRACT.md](M2-CONTRACT.md) 中三份 JSON 的字段、表达式 AST 与诊断码；A/B 可互用样例并行开发，无需互相等待。 |
| 2. 独立验收 | 扩展 `StageAgent` 实现按 `(logical, attempt, stage)` 对齐的白名单字段快照采集并替换样例；完成三类故障模型 $R_i$、`SameInjectionPoint`、Z3 联合求解及降级枚举的单测。 | 在受控小样本与两组 OkHttp 历史提交的 M1 切片上验证有限 Java 子集符号执行、异常表传播、有界展开截断、非强制合取 `guard_details` 与 `RETRY` 候选二次核验。 | 各自模块通过独立自动化测试，交换样例输出并完成交叉审阅。 |
| 3. 联合验收 | 通过 `solve_paths` 串联 M1 冻结产物、B 的 `extract_paths`、真实状态采样与 Z3 联合求解，在 Harness 上执行生成的 `FaultPlan`；归档 OkHttp 三案例与两组历史提交的求解与回放统计。 | 核对联合流程中的路径条件、符号变量溯源与超界/未知诊断；排查因路径抽象或建模不足导致的 `SAT` 但运行失败案例。 | 跑通 M1 → M2 → Harness 端到端闭环，产出包含“求解成功但运行失败”比例、407 与网络故障分项统计及失败归因的验收报告。 |

## 合并到 main 的条件

- 已冻结的 `work/m1/` 代码与 53 项 M1 测试保持不变并通过回归检查。
- `extract_paths` 与 `solve_paths` 均可在仓库根目录以相对路径运行，所有路径参数、JAR 路径与工作区外依赖通过命令行参数或环境变量传入，产物与日志不残留本机绝对路径。
- 正确消费 M1 契约边界：读取 `guard_details` 时不强行合取参数/接收者侧的非直接守卫；消费无 hook `RETRY` 候选前核实请求身份与重试条件；遇到 M1 的 `DEPTH_CUTOFF_SUMMARY` 或 `CALL_TARGET_INCOMPLETE` 时如实传播截断/未知状态。
- 所有超界、`UNSAT`、`UNKNOWN`、超时、`NO_CORRESPONDENCE` 与 `FALLBACK_ENUM` 均显式落盘，不以空列表掩盖失败。
- 验收报告明确给出三案例与两组历史提交的求解产出、Harness 回放结果、407 与网络故障分项数据以及“求解成功但运行失败”比例及归因；双方交叉审核同一份版本化输出。
