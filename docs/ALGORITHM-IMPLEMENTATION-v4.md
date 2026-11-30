# HTTP客户端依赖升级回归检测：算法与实现说明

对应架构图：`figures/recovery-test-completion-flow-v4.svg`。

本文是一份按现有软件工程术语编写的开发说明。已实现的是三条自然历史的回放程序和独立Z3接口示例，M1—M5自动检测器尚未全部实现。以下工具组合是实施选择，不是已经集成通过的产品。

## 1. 研究任务与输入输出

任务：给定应用使用的旧HTTP客户端版本、新版本和应用项目，自动分析哪些异常处理路径受升级影响；选择、修改或生成测试，在新旧版本上执行相同输入与故障注入配置，识别新增回归。

外部输入只有三项：旧依赖版本、新依赖版本、应用项目。项目应包含构建配置、已有测试以及所需测试环境。diff由系统根据两个版本自动计算。版本号必须解析到不可变提交及实际使用的JAR哈希。API迁移时使用明确的适配代码，单独评价，不能把适配错误算依赖缺陷。

输出：
- 确认的回归：受影响代码位置、生成的测试、故障注入配置、新旧运行结果、缩减后的复现。
- 当前测试均通过、两版均失败、旧败新过、正常条件已有失败等具体结果。
- 缺少适用断言、无法对应注入位置、构建/环境失败、分析超时等未解决情况。

最终正确性以适用的已有断言或合法的独立检查为依据。执行路径或结果不同不自动等于缺陷。

第一版范围：Java、同步HTTP/1.1请求、单个故障配置最多激活一次、有界重试。处理重发、认证、错误传播和受支持的资源释放。并发调度、HTTP/2和复杂异步回调另外扩展，不默认全部支持。

## 2. 总体实现结构

```text
输入旧版、新版、应用项目
    │
    ▼
M1 变更影响分析
Git diff → CFG/PDG → 程序切片
    │ 代码切片、语句对应、相关调用
    ▼
M2 符号执行与约束求解
路径条件 → 同一输入下两版本行为比较 → 故障注入配置
    │ 路径条件、输入、前置操作、故障参数
    ▼
M3 回归测试选择
覆盖信息 + 执行轨迹 + 已有断言
    ├─ 可直接复用 ──────────────────┐
    ▼                              │
M4 测试生成与测试增强               │
AST编辑 → 编译 → 搜索与执行反馈      │
    └──────────────────────────────┤
                                   ▼
M5 差分测试、回归判定和测试缩减
```

图表示模块职责，实际运行是迭代过程。M2需要前置操作时可以直接读取输入项目中的已有测试，不必等待M3。M3负责完整的测试选择与断言分析。更改输入、前置操作或状态相关配置后，重新运行必要操作并更新M2路径条件；已经建立的静态CFG/PDG可以缓存。

没有独立的“先运行所有测试”步骤。源代码构建、相关测试执行、动态插桩均按需要执行。

## 3. 技术栈及需实现的边界

| 任务 | 工具选择 | 提供什么 | 仍需实现什么 |
|---|---|---|---|
| 版本源码与构建 | Git、原项目Maven/Gradle | diff、源码、class/JAR | 版本隔离、实际依赖核验 |
| 源码对应 | GumTree | AST修改及语句对应 | 对应到字节码，处理不确定匹配 |
| 程序分析 | classic Soot | Jimple、异常CFG、调用图、指向分析基础 | 数据/控制依赖、跨方法切片、关键调用识别 |
| 约束求解 | Z3 | SMT可满足性求解 | Jimple有界符号解释器、版本间约束、环境关系 |
| 执行观察 | Java agent + ASM | 插桩能力 | 请求/尝试ID、分支值、相关字段与断言记录 |
| 测试解析和修改 | JavaParser + symbol solver | Java AST、符号解析 | 合法编辑操作、断言适用性判断 |
| 测试运行 | JUnit、独立JVM、必要时容器 | 测试启动与结果 | 重置、统一超时、结果分类 |
| 故障控制 | 固定独立HTTP服务端或Netty | 接收/发送事件、连接控制 | 故障触发、请求对应、参数执行 |
| 调度 | Python heapq、SQLite/JSONL | 队列与持久化 | 搜索、去重、预算与日志 |

CFG和PDG分别存储，不能将控制流边直接当作控制依赖边。Soot不自动完成本文所有分析；Z3不自动读取Java；ASM不自带业务级断言分析。第一版无需训练神经网络或使用GPU。

分析器可使用JDK17；历史目标依赖在适配的独立JDK中执行。锁定经过联调的工具版本后再正式实验，不将某个工具支持一种语言等同于整个链路已经兼容。

## 4. M1：变更影响分析

### 4.1 输入输出

输入：两个版本的源码与构建配置、应用调用入口。输出：diff、方法/语句对应、CFG、PDG、受影响代码切片、相关调用位置。

程序切片只用于分析。执行测试时始终运行原始依赖JAR，不删除生产语句。

### 4.2 自动计算差异

使用Git将版本名解析为提交，获取各自源码，计算diff。使用GumTree对应方法和语句，记录增加、删除、修改。删除语句以旧版本位置为分析起点，新增语句以新版本位置为起点，不能只分析新版中的行号。

代码位置使用：版本哈希、类名、方法描述符、字节码位置、可选源码行号。行号用于展示，方法描述符和字节码位置用于插桩；调试信息缺失时保留“无法精确对应源码”的状态。

### 4.3 构建控制流图CFG

每个方法建立CFG。节点为Jimple语句或基本块，边分为正常、分支、异常、返回等。包含catch、finally以及支持的隐式异常。调用图记录可能调用目标；跨方法路径分析沿调用/返回关系进行，并保持调用上下文，避免从错误调用点返回。

必须同时保留正常路径和异常路径。正常测试未经过某个catch，不能将其从静态分析中删除。

CFG结构示例：

```text
nodes[node_id] = {method, statement, kind, source_location}
normal_successors[node_id] = [...]
exception_successors[node_id] = [(exception_type, handler_node), ...]
call_targets[node_id] = [...]
```

### 4.4 构建程序依赖图PDG

PDG节点仍对应程序语句，边表示依赖：
- 数据依赖：变量定义到使用；包括通过保守指向分析得到的字段读写依赖。
- 控制依赖：某个分支结果决定一条语句是否执行。由包含异常边的CFG计算后支配关系，再求控制依赖。

跨方法切片增加实参/形参、返回值和调用关系；可按系统依赖图SDG的标准方法组织，但MVP可以先限制调用深度。未解析的反射或原生调用不可视为无副作用，应保守处理或标未知。

```text
PDG.data_edges = [(definition, use), ...]
PDG.control_edges = [(predicate, controlled_statement), ...]
PDG.parameter_edges = [(actual, formal), ...]
```

### 4.5 程序切片

先从变更语句做前向切片，找到可能受影响的关键调用。关键调用包括请求实际发送、认证器调用、向调用者返回异常、连接归还等。每个支持的库通过方法描述符和数据来源识别这些调用；适配按库/版本族复用，不能按每个缺陷专门编写。

对选中的关键调用，再做完整后向切片，保留控制它的所有判断和数据定义。没有变化的retryEnabled、请求体可重放性等条件也必须保留。

切片与调用可达性用于缩小范围；后续符号执行仍保留原CFG中的路径结构。对切片外语句，仅在有可靠摘要时跳过或总结其影响，不能忽略会改变相关状态的代码。

```python
changed = map_changed_statements(diff, old_ir, new_ir)
affected = forward_slice(pdg, changed)
selected_calls = affected & supported_calls
required = backward_slice(pdg, selected_calls)
# required保留未变更但影响执行的判断和数据定义
return cfg, pdg, required, statement_mapping
```

### 4.6 验收

已知案例中，不能只保留isRecoverable之类的局部判断而漏掉外层开关。资源释放须区分关闭socket、归还连接池与丢弃连接。图未建成、调用未知、源码匹配失败应可见，不计为“没有风险”。

## 5. M2：符号执行、约束求解和故障注入

### 5.1 输入输出

输入M1的代码切片、CFG、语句对应及可用测试操作。输出：新旧路径条件、使相关行为不同的输入、前置操作与故障注入配置。无解、超时、未支持操作分别记录。

### 5.2 符号执行

符号状态记录当前位置、局部变量的符号表达式、受支持对象字段、累计路径条件、调用栈与展开次数。遇到分支分别探索真/假路径；遇到赋值更新表达式；遇到异常按异常类型和catch顺序进入对应处理器。

```python
worklist = [initial_symbolic_state]
while worklist and within_limits():
    state = worklist.pop()
    instruction = cfg[state.pc]
    for next_state in symbolic_step(instruction, state):
        result = solver.check(next_state.path_condition)
        if result == SAT:
            worklist.push(next_state)
        elif result == UNKNOWN:
            record_unknown(next_state)
```

MVP支持：布尔值、Java整数比较与运算、局部赋值、有限异常类型、已建模字段和少量纯函数。Java int/long原则上分别用32/64位BitVec保持溢出语义；若简化为数学整数，必须明确并强制不会溢出的取值范围。字符串/数组可先限制到测试中已有有限值。反射、复杂并发与未知库方法标未知，不让任意未解释函数的SAT代替可达性证明。

### 5.3 新旧路径条件比较

目标是相同外部输入下的可观察行为差异，而不是所有分支差异。先对应相关调用，再比较请求次数/内容/目标、返回结果、异常和受支持的资源操作。内部方法重命名但外部效果相同，不自动作为测试目标。

给旧路径π0、新路径π1构造：

`PC0(u, s0, z0) ∧ PC1(u, s1, z1) ∧ DifferentObservedBehavior(π0, π1)`。

u为共享测试输入；s0和s1是各版本各自的运行状态；z0/z1是相同外部故障产生的版本特定结果。没有异常模型时，这只是程序层约束，不能直接变成可执行故障。

例：旧版本接收407后调用代理认证器，新版本调用普通认证器。路径条件包含“使用HTTP代理”“收到407”等，认证器返回内容及后续处理还要纳入相关路径。代码层调用不同只产生待执行测试，不代表已经确认错误。

采用有界展开控制路径数量。先导可取最多3次发送、调用深度4、每目标200条局部路径、每次SMT 2秒；这是试验起点，应在正式评估前冻结。超界、UNKNOWN、超时均不表示安全。

### 5.4 按需获取运行状态

连接池、路由等状态不能让求解器任意赋值。先复用已有测试中的正常前置操作，在旧/新版本分别执行，再捕获相关切片需要的有限字段和基本类型。

agent在支持的I/O位置和相关调用处记录状态；不尝试序列化整个JVM堆。对象用单次运行内ID表示，跨版本通过同一业务请求和数据来源对应，不能比较对象地址或假定字段同名即相等。

修改输入、前置操作、相关配置后重采状态。异常发生后的字段更新由符号执行继续处理，不能把故障前字段值直接当作异常处理入口值。

### 5.5 将路径条件转换为故障注入配置

固定一组通用操作：

| 操作 | 触发位置 | 执行内容 |
|---|---|---|
| 扣留响应 | 服务端读完目标请求体 | 暂不返回响应 |
| 关闭连接 | 目标连接建立/目标阶段 | 关闭连接 |
| 截断响应 | 响应已发送部分字节 | 终止剩余发送 |
| 返回协议状态 | 服务端收到目标请求 | 返回407/408/503等受支持响应 |

407是协议挑战，统计时与网络故障分开。没有在特定环境验证过的操作不默认支持。

对版本i，故障模型 `Ri(si, F, zi)` 描述外部配置F可能导致哪些异常/返回状态/受支持状态更新。来源是协议语义、局部异常传播分析和通用校准运行，不是未来修复代码。

联合求解：

`PC0 ∧ PC1 ∧ DifferentObservedBehavior ∧ R0 ∧ R1 ∧ SameInjectionPoint`。

SameInjectionPoint表示两个版本在相应逻辑操作的同一阶段执行相同配置，不要求同一墙钟时刻或全局第N个socket。找不到共同位置就记录无法对应。

求解器只选择驱动能控制的参数，例如请求字段、正超时设置、响应延迟、故障次数。异常类型是物理操作的派生结果，不能直接随意赋值后在catch里抛异常。

示例配置：

```json
{
  "operation": "proxy_request",
  "attempt": 1,
  "trigger": "request_received",
  "fault_type": "reply_status",
  "status": 407,
  "headers": {"Proxy-Authenticate": "Basic realm=localhost"},
  "max_activations": 1,
  "subsequent_response": 200
}
```

故障模型可能给出多个运行结果；SAT只代表模型中存在一种结果。必须执行检查是否真的发生。缺少精确模型时可降级为该切片范围内的故障枚举，但必须标明来源，不能把枚举收益全算到求解算法。

## 6. M3：回归测试选择、覆盖分析与断言分析

### 6.1 输入输出

输入相关代码位置、目标路径、故障配置、项目已有测试。输出可直接复用的测试、需要增强或新建的测试，以及检查缺失或适用性不确定的信息。

### 6.2 候选测试选择

先用调用关系和已有覆盖信息找可能执行相关代码的测试，避免执行整个套件。按需运行候选，记录分支轨迹、相关调用、故障事件及断言。

JaCoCo行/分支覆盖可以筛选候选，但不能独立证明特定异常路径被执行。具体路径需要agent记录的分支/异常/调用顺序来确认。

覆盖矩阵按测试与目标路径组织，每格至少有：阶段是否到达、目标路径是否执行、故障是否激活、相关断言是否执行。未运行的预测覆盖标UNKNOWN。

### 6.3 断言分析

第一版注册JUnit4常见API：assertEquals、assertTrue、fail和预期异常。记录断言位置、实际值来源、预期值及执行状态。从实际值参数做后向切片，分析其是否来自受影响的响应、异常、记录请求或业务查询。

链式断言和自定义检查需要单独适配，不能仅凭方法名含assert就假定可识别。静态相关性只表示值得复用，不能证明断言足够强。

复用前检查适用性：原fixture、输入前提、期望值成立条件是否保持。仅修改受控故障也可能使“必须返回200”的断言不再适用；不能一律把正常路径断言搬到任意故障下。根据已有测试/明确要求不能确认时，记为不确定。

没有适用断言时：仍可生成测试观察差异，但M5不得宣布业务错误。不能用旧版输出自动生成“唯一正确答案”；旧版也可能有缺陷，新版也可能是有意行为改变。

### 6.4 选择算法

测试很多时用贪心集合覆盖选择能够验证多个目标的测试，优先实际已知覆盖且有适用断言的测试：

`priority(t) = 未处理且已知可覆盖目标数量 / (估计运行成本 + 估计编辑成本)`。

未测的覆盖是探索候选，不计作已覆盖。这里只是调度启发式，不保证对动态语言特性、未知调用的完整测试选择。

处理分支：可直接运行则跳过M4；需要修改则进入M4；缺少驱动则组合公开测试操作；缺少断言则记录这一事实并继续有限的行为观察。

## 7. M4：搜索式测试生成与测试增强

### 7.1 编辑范围

以已有测试为初始程序，用JavaParser编辑AST。允许：修改合法参数、插入已有公共API前置操作、改变合法超时设置、配置故障注入、复用适用断言。资源操作必须满足顺序，例如得到response后才能close。

禁止修改被测依赖生产代码、强改连接池内部状态、直接抛异常假装网络失败、复制事后修复测试的断言、为改变PASS/FAIL修改期望值。

没有合适测试时，可从已有fixture和公共API调用组合一个新驱动；断言来源仍遵守M3的约束。

### 7.2 搜索表示与优先级

每个候选只需要保存测试ID、AST修改列表、前置操作、故障配置和执行反馈。用有界优先队列搜索，排序可采用：

`(修改操作数, 未满足的路径控制条件数, 归一化分支距离, 估计运行成本)`。

这是搜索式测试生成的实现选择。对未满足条件 `x > c`，分支距离可取 `c-x+1`，满足时取0，再用`d/(d+1)`归一化。对离散类型用有限匹配距离。此距离只指导可控输入/前置操作，不对业务断言臆造梯度。

输入候选集合必须有限或有次数上限，防止无限遍历一处低成本修改。不同目标轮转分配时间，每个目标设独立上限。

### 7.3 编译与执行反馈

每次编辑做符号/类型检查，使用原构建命令编译。编译失败属于生成失败，不是业务缺陷。接着运行目标测试：

| 实际问题 | 下一种编辑 |
|---|---|
| 未进入目标请求 | 输入或前置操作 |
| 注入未成功 | 注入位置或配置 |
| 产生其他异常/响应 | 故障类型或参数 |
| 进入相关代码但条件阻止执行 | 可控配置或合法前置操作 |
| 路径已执行但断言未执行 | 检查测试控制流及原断言适用性 |

输入或前置操作改变时，重新采样所需运行状态，并更新M2路径条件。只调整不影响前置状态的故障参数时，可复用静态图和未失效状态，但故障结果仍需重新验证。

失败只排除本次输入、状态和故障参数组合。没有分析依据时不能排除整个故障类型。

## 8. M5：差分测试与回归判定

### 8.1 运行方法

在两个独立JVM/容器分别加载旧新依赖，使用同一个测试程序（必要API适配公开记录）、相同输入、语义一致的初始状态和同一故障配置。每次重置服务端、数据库或其他fixture。两个版本使用同一固定服务端实现，避免MockWebServer随被测OkHttp一起升级的混杂。

运行正常和故障条件的四个组合。重复数在实验前固定，交替版本次序，保存每次日志。故障激活失败、LinkageError、环境启动失败、超时原因不明等不计作业务断言FAIL。

### 8.2 判定次序

1. 无适用断言或其适用性不确定：记录行为差异，需进一步确认。
2. 正常条件下任一版本失败：分别记录结果，单独分析；不直接归为故障恢复回归。
3. 正常两版均通过后，比较故障结果：

| 旧版 | 新版 | 结论 |
|---|---|---|
| PASS | FAIL | 确认当前适用检查下的新增回归 |
| PASS | PASS | 当前测试未发现回归 |
| FAIL | FAIL | 旧版也失败，比较失败原因；可能是不同缺陷 |
| FAIL | PASS | 可能修复旧问题，需结合预期确认 |

断言规则可以显式依赖故障模式，例如正常成功、故障时正确报告错误；并非要求四次返回相同值。只有仍有效的业务/接口要求才作为判定依据，已明确改变的产品行为不能机械沿用过时断言。

### 8.3 测试缩减

对已确认失败使用Delta Debugging：将前置操作或输入拆分为若干块，尝试删除，保留仍满足对照判定的简化版本，再细分。交替缩减输入、前置操作和故障操作，每次重新验证正常与故障结果。

输出较短复现。只有达到固定点并检查指定单项删除操作后，才声明相应范围内的1-minimal；不声称全局最短。

## 9. 数据结构与模块接口

以下是程序字段，不是新的理论概念。均可JSON保存并带schema_version。

```text
版本记录：源码SHA、JAR哈希、构建命令、JDK、适配代码
代码位置：版本、类名、方法描述符、字节码位置、源码行号
程序图：CFG、PDG、调用图、语句对应
路径记录：旧路径、新路径、路径条件、受支持变量、展开界限
测试记录：测试ID、fixture、调用关系、覆盖、断言位置及适用性
故障配置：逻辑请求、尝试、执行阶段、类型、参数、次数
运行记录：版本、测试、输入、故障配置、环境、激活次数、轨迹、断言结果
```

接口建议：

```text
analyze_changes(old_version, new_version, project) -> program_analysis
solve_paths(program_analysis, seed_tests, runtime_states, limits) -> test_goals
select_tests(test_goals, existing_tests, coverage, assertions) -> test_jobs
generate_tests(test_job, allowed_edits, limits) -> tests
run_differential_tests(test, old_version, new_version, environment) -> results
classify_results(results, assertion_applicability) -> conclusion
reduce_test(test, conclusion, limits) -> reduced_test
```

完整伪代码：

```python
def detect_upgrade_regressions(old_version, new_version, project, budget):
    analysis = analyze_changes(old_version, new_version, project)  # M1
    seeds = find_related_tests(project.tests, analysis.call_graph)
    # 仅取得相关驱动和fixture；必要的执行信息随后按需获取。
    pending = schedule_changed_code(analysis)
    reports = []

    while pending and budget.remaining():
        region = pending.pop_round_robin()
        states = collect_states_if_required(region, seeds)
        goals = solve_paths(region, seeds, states, budget)         # M2
        record_analysis_diagnostics(goals)  # 包含无解、超时、未知
        for goal in goals:
            jobs = select_tests(goal, seeds, project.test_index) # M3
            for job in jobs:
                tests = [job.original_test] if job.reusable else generate_tests(job, budget) # M4
                for test in tests:
                    if test.input_or_setup_changed:
                        states = rerun_setup_and_record_states(test)
                        goal = update_path_conditions(region, states, test)
                        if goal.unsupported_or_unsatisfiable:
                            record_analysis_status(goal)
                            enqueue_allowed_changes(pending, region, test, goal)
                            continue
                    applicability = check_assertion_applicability_again(test, job)
                    results = run_differential_tests(test, old_version, new_version, project.environment)
                    if not results.execution_valid:
                        record_infrastructure_or_injection_failure(results)
                        enqueue_allowed_changes(pending, region, test, results)
                        continue
                    if not results.target_path_reached:
                        record_search_feedback(results)
                        enqueue_allowed_changes(pending, region, test, results)
                        continue
                    conclusion = classify_results(results, applicability)  # M5
                    if conclusion.confirmed_regression:
                        test = reduce_test(test, conclusion, budget)
                    reports.append((test, conclusion, results))
    return reports
```

伪代码中的函数均有实际开发工作，不能因接口已写就声称自动检测器已完成。无解、超时、无断言等应输出记录，不能被空列表悄悄隐藏。

## 10. 建议开发目录与验收顺序

```text
analysis-java/
  VersionDiff.java
  ControlFlowAnalysis.java
  ProgramDependenceAnalysis.java
  ProgramSlicing.java
  SymbolicExecution.java
instrumentation-java/
  Agent.java
  BranchRecorder.java
  RequestRecorder.java
  AssertionRecorder.java
fault-server/
  HttpServer.java
  FaultInjection.java
test-generation-java/
  TestParser.java
  TestEditor.java
python/
  constraint_solver.py
  test_selection.py
  search.py
  runner.py
  result_analysis.py
  delta_debugging.py
```

1. 先运行已提供的三案例复现，验证版本加载、固定服务端及结果分类。
2. 实现agent记录与故障控制，确认同一请求的阶段可在两个版本对应。
3. 实现M1，人工检查若干自然diff的切片，确认未丢失未变更守卫。
4. 实现M2的有限Java子集和三种故障配置，记录求解成功但运行失败的比例。
5. 实现M3的JUnit4检查和M4的有限编辑，缺少适用断言时明确停在行为差异报告。
6. 接入M5、缩减与全部错误分类。
7. 使用未参与开发的自然历史，验证是否优于相同工具能力与预算下的简单故障枚举。

每一步通过自己的验收再扩展支持范围，不先承诺任意Java库自动分析。断言不足、源码映射不准、路径爆炸、故障难以实现分别测量，不能用总成功率掩盖。

## 11. 数据使用与论文验证

当前启动包有12条自然历史：3条OkHttp升级回归已复现，9条源码候选未执行；主批次54次执行，45通过、9预期失败。完整应用业务回归确认0，升级前公共oracle未重建，因此盲测合格确认任务0。这些数字没有因本文细化而增加。

已知三例用于调试，不能作为自动发现的论文成绩。正式任务需隔离旧/新代码与当时已有测试，隐藏后续修复、报告和新增测试。自然控制任务未发现问题只能记录“预算内未发现”，不自动作为已证明安全的负例。

必须比较的强基线：相同代码切片、测试种子、断言、故障服务端和时间预算，使用阶段枚举或普通定向搜索，不进行新旧路径条件联合求解。测量独立回归数量、首次发现时间、总成本及未知/环境失败比例。

消融：去掉版本间路径条件比较、去掉已有测试复用、去掉执行反馈引导。成本包含建图、求解、编译、校准、测试和人工适配。当前方法是一项研究假设；若简单枚举同样有效，就应简化算法，而不是增加自定义概念。
