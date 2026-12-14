# M1 接口契约草案

本草案供 A、B 联调评审。结果采用 UTF-8 JSON，初始 `schema_version` 为 `1`。内部 Java 表示由实现决定。

[最小联调样例](../../work/m1/fixtures/change-set-minimal/README.md)给出了本草案的一份具体 JSON 表示。

## A 交给 B 的 change_set

| 字段 | 内容 |
|---|---|
| `schema_version` | 整数 `1` |
| `old_version`、`new_version` | 每侧的完整 `commit_sha`、`jar_sha256`、构建命令或来源、JDK 与适配信息。缺项在诊断中记录。JAR 路径由运行参数提供。 |
| `changes[]` | `id`、`kind`（`ADD`、`DELETE`、`UPDATE`、`MOVE`）、`scope`（`CODE`、`COMMENT` 或 `UNKNOWN`）、`old_location`、`new_location` 和匹配依据。 |
| `statement_mappings[]` | 已匹配语句的双侧位置及依据。无法可靠匹配时使用诊断记录具体位置。 |
| `diagnostics[]` | `code`、`message`、涉及版本侧，及可用的 `change_id` 或位置。 |

源码位置包括仓库相对路径、类的二进制名、方法名、JVM 方法描述符及 1 起算的源码行号。匿名类与局部类按源码先序推算 `$N` / `$NLocal` 二进制名，并在提供同侧 JAR 时以类表及字节码元数据交叉校验回填；其构造器因可能含编译器捕获参数，描述符保持 `null`。未知字段用 `null` 并附诊断。新增的旧位置为 `null`，删除的新位置为 `null`。无法可靠取得任一必需侧位置的修改，保留已有位置和失败原因。注释变更可追溯，切片入口使用代码变更；归一化须有相同文本或等效映射的证据。

方法形参变更可附带 `parameter_indices`，其中 `old_index`、`new_index` 从 0 起算，按各侧 JVM 方法描述符中的参数顺序计数。索引计入构造器隐式参数，不含实例接收者。缺少该侧参数位置时索引为 `null`。

## B 交给下游的 program_analysis

| 字段 | 内容 |
|---|---|
| `schema_version`、`old_version`、`new_version` | 与输入保持一致。 |
| `changes[]`、`statement_mappings[]` | 保留原始关联，并附有证据的 Jimple 位置引用。 |
| `graphs` | 按版本记录 CFG 节点、正常边、分支边与异常边，PDG 记录数据依赖与控制依赖，调用关系注明解析范围。 |
| `affected_calls[]` | 每侧每个调用或异常出口的锚点、关联 `change_id`、前向可达证据、逐锚点后向切片及其守卫位置。 |
| `stage_candidates[]` | 按本侧 hook 或通用启发式记录静态阶段与候选 boundary，附映射依据或 `NO_CORRESPONDENCE`。实际 `logical`、`attempt` 与因果一致性由运行记录提供。 |
| `status`、`diagnostics[]` | `OK`、`PARTIAL` 或 `FAILED`，附原因与受影响范围。图缺失、字节码不匹配、源码映射失败、未知调用和达到深度界限各自留痕。 |

图节点按版本、类、方法描述符和方法内的 Jimple 单元标识定位。源码行号和字节码偏移可选，Jimple 序号只在当前分析产物内有效。多条单元对应同一源码行时保留候选，交由上下文缩小范围。每份结果记录实际使用的调用深度。当跨方法边因达到调用深度上限被截断时，已解析直接调用使用 `DEPTH_CUTOFF_SUMMARY` 维持调用点与 `CALL_OUTCOME` 的过程内连通，同时仍记录 `DEPTH_LIMIT` 诊断。

提供参数索引的变更使用同侧、同一 JVM 方法的对应 `@parameter` 单元。该单元缺失时保留诊断。无参数索引时按源码行定位。

多行表达式语句、局部变量声明、返回语句及其首行多行方法调用变更可在 `changes` 或 `statement_mappings` 的 `old_source_invocation`、`new_source_invocation` 中提供语句末行和首行调用的完整 JVM 签名。没有同源码行候选时，B 要求该签名在同一方法的类文件字节码和 Jimple 中各出现一次，字节码调用行等于源码行，Jimple 调用行落在 AST 语句范围内。匹配结果按侧标为 `BYTECODE_INVOCATION`，该节点保留 `bytecode_call_line` 供复核。

位于 Java 8 `LambdaExpression` 体内（且不跨越嵌套匿名类或方法声明边界）的 `changes` 与 `statement_mappings` 可按侧提供布尔标记 `old_in_lambda` / `new_in_lambda`（仅在为 `true` 时输出）。无参数索引且该侧带 `*_in_lambda: true` 时，B 优先在同一 `binary_class_name` 的 `lambda$*` 合成方法中按源码行（及必要时的 `*_source_invocation`）匹配，优先按宿主方法名收窄并在唯一命中时记 `*_jimple_basis` 为 `LAMBDA_SYNTHETIC`；若同侧同时带 `IF_HEADER` 且命中含 `@caughtexception` 处理器，同样排除捕获赋值并保留 `*_raw_jimple`。

方法声明及其直接修饰符、字段声明可按侧提供 `declaration_targets`。直接 Jimple 候选为空时，B 用完整 JVM 方法标识匹配图的 `ENTRY`，或用声明类、字段名及类型匹配分析图内的读写单元。结果按侧存入 `old_declaration_evidence` 或 `new_declaration_evidence`，记录 `basis` 和图节点编号 `nodes`。前向分析使用这些节点作为种子。统计分别保留直接 Jimple 候选数和仅由声明取得证据的变更侧数。缺少读写点的字段保留空列表和诊断。

未初始化的局部变量声明可以使用 `LOCAL_DEFINITION`。A 按 JDT 变量绑定记录可核验赋值的行号及右侧字段或调用签名。B 要求每处赋值只有一个匹配单元，且这些单元写入同一个 Jimple 局部变量。变量声明和独立报告的类型节点可以引用同一组赋值证据。

### 补充定位规则（2026-12-12）

- **同行 Lambda**。可按 `*_source_invocation.target` 与候选行的 `declared` 完整签名消歧。单行调用允许 `end_line` 等于变更行。仍有歧义时保留诊断，不扩大到外层语句。
- **局部声明**。`LOCAL_DEFINITION` 也适用于无初值或以 `null` 初始化的单变量声明、声明片段、声明名及直接的 `null` 初值节点。普通使用点和多变量声明不适用。`null_initializer: true` 标明声明含空初值。无直接指令时，`*_declaration_evidence.nodes` 指向后续赋值，不能据此推断初值被读取。
- **赋值核验**。每条 `definitions` 记录包含 `line` 和一个右值字段。`invoke`、`field`、`constructor` 按完整签名匹配。构造赋值按分配行匹配，要求唯一到达的对象分配和紧邻复制前的同一对象构造调用。`string` 按字符串值匹配，`null: true` 表示空常量。常量须与至少一条非常量赋值写入同一局部变量，允许同一行经唯一前驱复制。每条赋值必须对应不同且唯一的写入单元，否则保留诊断。
- **补充证据**。`changes` 可提供下表的 `old_seed_hint` / `new_seed_hint`。仅在方法位置完整、精确行和字节码调用均未命中时核验。带形参索引、声明目标或 Lambda 标记时跳过。唯一匹配时写入 `*_jimple_basis` 和 `*_jimple`。
- **语句范围**。精确行、字节码调用和补充证据均未命中时，`changes` 可按 `*_enclosing_statement` 的 `start_line` 和 `end_line` 回退（从 1 开始，含两端）。保留同方法范围内的单元，标记 `ENCLOSING_STATEMENT`。控制结构只取条件，字段初始化只取变量片段，Lambda 只取唯一确定的合成方法。形参、声明目标和纯结构变更不回退。

| `basis` | A 提供的证据 | B 核验及语义 |
|---|---|---|
| `CONSTRUCTOR_CALL` | 当前侧对象创建的完整构造签名 `target` | 在 `*_enclosing_statement` 内匹配同签名构造调用，不受对侧匿名类动作类型影响。 |
| `ANONYMOUS_CREATION` | 创建表达式的匿名类二进制名 `owner` | 在宿主类和语句范围内匹配该类唯一的构造调用，不推算捕获参数，不跨入回调体。 |
| `JUMP_GUARD` | 未标号跳转类型 `jump`、是否为 switch 选择器、条件及循环或 switch 的行范围 | `break` 要求分支有结构内外后继，`continue` 要求正常 CFG 可沿循环内路径回到循环头。守卫是间接种子，不能视作跳转本身的指令。 |
| `NULL_ARGUMENT` | 紧随局部声明的返回调用、绑定到同一不可变局部的实参索引 | 调用签名、行范围和 Jimple 单元的 `null_arguments` 零基索引一致，取参数使用点。 |
| `NULL_GUARD` | 初始化后紧接的单调用赋值及其唯一 catch 首个空值判断 | 仅当调用的异常边经无分叉正常路径到达该判断，且 Jimple 比较两端均为空常量（`null_comparison`）时，取判断使用点。 |

输入缺少可确认的提交与工件对应关系时，相关分析结果标为 `PARTIAL` 或 `FAILED`。只有在所声明的分析范围内完成求解前的静态分析时，空的 `affected_calls` 才可解释为该范围内未找到受影响调用。

### 条件行、结构头与调用守卫

A 可以在 `changes` 和 `statement_mappings` 的相应侧提供 `old_source_role` 或 `new_source_role`，取值 `IF_HEADER` 或 `STRUCTURAL_ONLY`（两者互斥）。`IF_HEADER` 来自独立成行的单行 if 条件头，允许尾随左花括号。`STRUCTURAL_ONLY` 仅用于独立成行且不在本行产生独立 JVM 字节码指令的语法结构语句：不含资源的 `try {`、独立 `case / default:` 标签、无初始化器的局部变量声明、`do {`、恒真 `while (true) {`、空头部 `for (;;) {` 及独立空语句 `;`。`statement_mappings` 始终保留这些记录以维持全量 AST 对应；统计报告同时输出三层口径：全量 AST 口径（`total`、`both_located`）、拆分结构头后的可执行语句口径（`structural`、`executable_total`、`executable_both_located`、`executable_unlocated`），以及接入同批次 `javap` 字节码审计（`statement-evidence.json`）后扣除经独立证实无单条 Jimple 对应单元的编译器/IR 转换项（`compiler_or_ir_non_direct`，如 Soot 布尔常量折叠与 `finally` 内联 `continue;`）得到的 Jimple 可直连语句口径（`jimple_locatable_total`、`jimple_locatable_both_located`、`unexplained_unlocated`）。旧版 A 产物可继续作为输入。

带 `guard_analysis_version: 1` 的 B 报告使用以下约定。

| 字段 | 语义 |
|---|---|
| `old_raw_jimple`、`new_raw_jimple` | 仅在筛选实际发生的一侧出现。该侧有源码条件头标记、同一行存在判断，且候选包含异常表处理器入口的捕获赋值。原始列表保留全部候选；相应的 `*_jimple` 排除这些捕获赋值，`*_jimple_basis` 为 `IF_HEADER_EXCLUDES_HANDLER`。对代码变更，从筛选后的节点启动前向分析。异常图和其他位置的映射不受此筛选影响。 |
| `guards_by_port.site` | 从调用点按原深度反向遍历得到的判断节点，包含接收者、实参等依赖上的判断。 |
| `guards_by_port.outcome` | 从该调用的结果节点反向遍历得到的判断，包含正常返回或异常完成的依赖。与 site 中重叠的编号在两侧均保留。 |
| `guard_details[]` | 按守卫节点编号排序的分支视图，包含 `node`、`ports`、`branches`、`direct_labels`。旧报告可以缺少此字段。 |
| `direct_control_guards` | 以一条 `CONTROL` 边直接连到调用点的 `GUARD` 节点。 |
| `guards`、`backward_slice` | 对调用分别为两次搜索的守卫并集、节点并集。逸出 throw 和方法异常出口仍从单个锚点搜索，仅保留原字段。 |

以上集合表示给定分析范围内的静态依赖。具体执行了哪个分支仍需用路径条件或运行记录核实。

### B 侧扩展与 M2 读取约定

对每个锚点，`guard_details[].node` 引用本侧 GUARD，`ports` 标出从 `site` 或 `outcome` 能回溯到该判断。单端口锚点使用 `site`。`branches` 列出经过 CFG 核对的后继及标签，`TRUE` 和 `FALSE` 按 **Jimple 判断**解释，编译器可能反转源码条件。switch 的标签为十进制字符串或 `DEFAULT`。

```json
{"node":12,"ports":["site","outcome"],"branches":[{"target":13,"label":"3"},{"target":13,"label":"7"},{"target":20,"label":"DEFAULT"}],"direct_labels":["3","7"]}
```

`direct_labels` 沿用构造 CONTROL 边时的后支配关系，只列直接控制该锚点的后继标签。上例中 3 和 7 共用同一后继，条件为二者之一。空数组表示没有直接极性证据。只出现在参数、接收者或被调方法中的判断也可能进入切片，M2 应避免将全部分支强制合取。

#### 调用绑定与图范围

- ASM 读取 `LambdaMetafactory.metafactory / altMetafactory` 的实现句柄，与 Jimple 的调用者、工厂签名、目标签名和句柄类型核对。`resolution=LAMBDA_FACTORY` 的记录包含 `lambda_target`、`sam`（函数式接口方法）、`handle_kind`、`lambda_entry`（目标未入图时为 null）。创建点经 `LAMBDA_FACTORY_SUMMARY` 连接自身结果。
- 同一方法内，函数式接口调用的接收者沿局部复制或类型转换只有一个到达定义，并能核对接口签名时，调用记录的 `lambda_factory` 指向创建点。以实际调用点为令牌连接入口、捕获量和实参、正常返回与异常返回。虚方法引用保持开放分派摘要。经字段、跨方法传递或多来源合并的回调仅保留可证明的绑定与常规保守调用分析。
- 每侧的 `requested_owners` 含源码、hook 和显式 owner，`expanded_owners` 为同 JAR 额外类，`owners` 为二者并集。仅扫描初始类的一跳调用，优先方法引用目标、布尔 getter，再按类名选取其余直接调用及无参非 void 方法的声明类。每侧 `expansion_limits` 默认限制额外 8 类、4,000 个节点和 20,000 条涉及新增节点的 CFG 与 PDG 边。达到类数上限且仍有候选时记录 `OWNER_LIMIT`，节点或边超限时记录 `OWNER_GRAPH_LIMIT`，按初始范围重建整侧图。

#### 无 hook 的候选阶段

本侧有有效 hook 行时沿用精确匹配。空表或缺表时保留 `HOOK_TABLE_UNAVAILABLE`，按下表生成 `HEURISTIC_CANDIDATE`。每项用 `method` 和 `hook_nodes` 标出所在方法、候选节点，用 `match_basis` 和 `evidence` 记录依据。只有包含该节点的后向切片才关联到 `affected_anchors`。两侧按阶段和模式汇总到 `stage_comparison`。没有任何候选时保留 `NO_CORRESPONDENCE`。

| 阶段 / 模式 | 证据 | 可提示的注入边界 |
|---|---|---|
| `CONNECT / invoke` | `JDK_IO_SIGNATURE`，匹配指定 JDK 连接或 TLS 握手签名 | `during_connect` |
| `READ_RESP / invoke` | `JDK_IO_SIGNATURE`，匹配指定输入流或 SocketChannel 读取签名 | `after_request_body_read`、`during_response_body` |
| `RECOVER_EXCEPTION / handler` | `IO_CATCH`，指定 I/O 异常的捕获入口 | 由下游核实 |
| `RETRY / invoke` | `IO_HANDLER_REENTRY`，受保护调用的异常值能到达该处理器，处理器又能沿正常 CFG 回到同一调用 | 由下游核实 |

签名和异常类型白名单见 [recovery_stages.py](../../work/m1/recovery_stages.py)。普通流读取也可能来自文件，重入也可能属于正常业务循环。阶段与边界均需结合实际请求和执行轨迹确认。
