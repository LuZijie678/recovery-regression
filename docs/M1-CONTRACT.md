# M1 接口契约草案

本草案供 A、B 联调评审。结果采用 UTF-8 JSON，初始 `schema_version` 为 `1`。内部 Java 表示由实现决定。

[最小联调样例](../work/m1/fixtures/change-set-minimal/README.md)给出了本草案的一份具体 JSON 表示。

## A 交给 B 的 change_set

| 字段 | 内容 |
|---|---|
| `schema_version` | 整数 `1` |
| `old_version`、`new_version` | 每侧的完整 `commit_sha`、`jar_sha256`、构建命令或来源、JDK 与适配信息。缺项在诊断中记录。JAR 路径由运行参数提供。 |
| `changes[]` | `id`、`kind`（`ADD`、`DELETE`、`UPDATE`、`MOVE`）、`scope`（`CODE`、`COMMENT` 或 `UNKNOWN`）、`old_location`、`new_location` 和匹配依据。 |
| `statement_mappings[]` | 已匹配语句的双侧位置及依据。无法可靠匹配时使用诊断记录具体位置。 |
| `diagnostics[]` | `code`、`message`、涉及版本侧，及可用的 `change_id` 或位置。 |

源码位置包括仓库相对路径、类的二进制名、方法名、JVM 方法描述符及 1 起算的源码行号。未知字段用 `null` 并附诊断。新增的旧位置为 `null`，删除的新位置为 `null`。无法可靠取得任一必需侧位置的修改，保留已有位置和失败原因。注释变更可追溯，切片入口使用代码变更；归一化须有相同文本或等效映射的证据。

方法形参变更可附带 `parameter_indices`，其中 `old_index`、`new_index` 从 0 起算，按各侧 JVM 方法描述符中的参数顺序计数。索引计入构造器隐式参数，不含实例接收者。缺少该侧参数位置时索引为 `null`。

## B 交给下游的 program_analysis

| 字段 | 内容 |
|---|---|
| `schema_version`、`old_version`、`new_version` | 与输入保持一致。 |
| `changes[]`、`statement_mappings[]` | 保留原始关联，并附有证据的 Jimple 位置引用。 |
| `graphs` | 按版本记录 CFG 节点、正常边、分支边与异常边，PDG 记录数据依赖与控制依赖，调用关系注明解析范围。 |
| `affected_calls[]` | 每侧每个调用或异常出口的锚点、关联 `change_id`、前向可达证据、逐锚点后向切片及其守卫位置。 |
| `stage_candidates[]` | 按版本族 hook 记录静态可识别的阶段和候选 boundary，附映射依据或 `NO_CORRESPONDENCE`。实际 `logical`、`attempt` 与因果一致性由运行记录提供。 |
| `status`、`diagnostics[]` | `OK`、`PARTIAL` 或 `FAILED`，附原因与受影响范围。图缺失、字节码不匹配、源码映射失败、未知调用和达到深度界限各自留痕。 |

图节点按版本、类、方法描述符和方法内的 Jimple 单元标识定位。源码行号和字节码偏移可选，Jimple 序号只在当前分析产物内有效。多条单元对应同一源码行时保留候选，交由上下文缩小范围。每份结果记录实际使用的调用深度。当跨方法边因达到调用深度上限被截断时，已解析直接调用使用 `DEPTH_CUTOFF_SUMMARY` 维持调用点与 `CALL_OUTCOME` 的过程内连通，同时仍记录 `DEPTH_LIMIT` 诊断。

提供参数索引的变更使用同侧、同一 JVM 方法的对应 `@parameter` 单元。该单元缺失时保留诊断。无参数索引时按源码行定位。

多行表达式语句、局部变量声明、返回语句及其首行多行方法调用变更可在 `changes` 或 `statement_mappings` 的 `old_source_invocation`、`new_source_invocation` 中提供语句末行和首行调用的完整 JVM 签名。没有同源码行候选时，B 要求该签名在同一方法的类文件字节码和 Jimple 中各出现一次，字节码调用行等于源码行，Jimple 调用行落在 AST 语句范围内。匹配结果按侧标为 `BYTECODE_INVOCATION`，该节点保留 `bytecode_call_line` 供复核。

位于 Java 8 `LambdaExpression` 体内（且不跨越嵌套匿名类或方法声明边界）的 `changes` 与 `statement_mappings` 可按侧提供布尔标记 `old_in_lambda` / `new_in_lambda`（仅在为 `true` 时输出）。无参数索引且该侧带 `*_in_lambda: true` 时，B 优先在同一 `binary_class_name` 的 `lambda$*` 合成方法中按源码行（及必要时的 `*_source_invocation`）匹配，优先按宿主方法名收窄并在唯一命中时记 `*_jimple_basis` 为 `LAMBDA_SYNTHETIC`；若同侧同时带 `IF_HEADER` 且命中含 `@caughtexception` 处理器，同样排除捕获赋值并保留 `*_raw_jimple`。

方法声明及其直接修饰符、字段声明可按侧提供 `declaration_targets`。直接 Jimple 候选为空时，B 用完整 JVM 方法标识匹配图的 `ENTRY`，或用声明类、字段名及类型匹配分析图内的读写单元。结果按侧存入 `old_declaration_evidence` 或 `new_declaration_evidence`，记录 `basis` 和图节点编号 `nodes`。前向分析使用这些节点作为种子。统计分别保留直接 Jimple 候选数和仅由声明取得证据的变更侧数。缺少读写点的字段保留空列表和诊断。

未初始化的局部变量声明可以使用 `LOCAL_DEFINITION`。A 按 JDT 变量绑定记录可核验赋值的行号及右侧字段或调用签名。B 要求每处赋值只有一个匹配单元，且这些单元写入同一个 Jimple 局部变量。变量声明和独立报告的类型节点可以引用同一组赋值证据。

输入缺少可确认的提交与工件对应关系时，相关分析结果标为 `PARTIAL` 或 `FAILED`。只有在所声明的分析范围内完成求解前的静态分析时，空的 `affected_calls` 才可解释为该范围内未找到受影响调用。

### 条件行、结构头与调用守卫

A 可以在 `changes` 和 `statement_mappings` 的相应侧提供 `old_source_role` 或 `new_source_role`，取值 `IF_HEADER` 或 `STRUCTURAL_ONLY`（两者互斥）。`IF_HEADER` 来自独立成行的单行 if 条件头，允许尾随左花括号。`STRUCTURAL_ONLY` 仅用于独立成行且不在本行产生独立 JVM 字节码指令的语法结构语句：不含资源的 `try {`、独立 `case / default:` 标签、无初始化器的局部变量声明、`do {`、恒真 `while (true) {`、空头部 `for (;;) {` 及独立空语句 `;`。`statement_mappings` 始终保留这些记录以维持全量 AST 对应；统计报告同时输出三层口径：全量 AST 口径（`total`、`both_located`）、拆分结构头后的可执行语句口径（`structural`、`executable_total`、`executable_both_located`、`executable_unlocated`），以及接入同批次 `javap` 字节码审计（`statement-evidence.json`）后扣除经独立证实无单条 Jimple 对应单元的编译器/IR 转换项（`compiler_or_ir_non_direct`，如 Soot 布尔常量折叠与 `finally` 内联 `continue;`）得到的 Jimple 可直连语句口径（`jimple_locatable_total`、`jimple_locatable_both_located`、`unexplained_unlocated`）。旧版 A 产物可继续作为输入。

带 `guard_analysis_version: 1` 的 B 报告使用以下约定。

| 字段 | 语义 |
|---|---|
| `old_raw_jimple`、`new_raw_jimple` | 仅在筛选实际发生的一侧出现。该侧有源码条件头标记、同一行存在判断，且候选包含异常表处理器入口的捕获赋值。原始列表保留全部候选；相应的 `*_jimple` 排除这些捕获赋值，`*_jimple_basis` 为 `IF_HEADER_EXCLUDES_HANDLER`。对代码变更，从筛选后的节点启动前向分析。异常图和其他位置的映射不受此筛选影响。 |
| `guards_by_port.site` | 从调用点按原深度反向遍历得到的判断节点，包含接收者、实参等依赖上的判断。 |
| `guards_by_port.outcome` | 从该调用的结果节点反向遍历得到的判断，包含正常返回或异常完成的依赖。与 site 中重叠的编号在两侧均保留。 |
| `direct_control_guards` | 以一条 `CONTROL` 边直接连到调用点的 `GUARD` 节点。 |
| `guards`、`backward_slice` | 对调用分别为两次搜索的守卫并集、节点并集。逸出 throw 和方法异常出口仍从单个锚点搜索，仅保留原字段。 |

以上集合表示给定分析范围内的静态依赖。具体执行了哪个分支仍需用路径条件或运行记录核实。
