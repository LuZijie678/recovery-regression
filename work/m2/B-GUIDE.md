# M2 B 侧 · 从 Jimple 到路径摘要

B 侧回答一个局部问题。给定 M1 指定的受影响调用或异常出口，执行到这里需要什么条件，之后可能产生什么可观察动作？入口为 [extract_paths.py](extract_paths.py)，输出遵循 [M2 v1 契约](../../docs/m2/M2-CONTRACT.md)。[本轮验收报告](../../docs/evidence/m2/part-b-acceptance.md) 将受控样本、历史提交和实机校准分开记录。

## 1　先沿着一对路径读代码

打开 [受控程序](tests/b_example.py) 的 `SOURCE` 和 `MODEL`。Demo 的 `send` 与 `read` 是受控 I/O 替身，动作语义由模型明确声明。旧版允许重发的超时阈值是 5001，新版是 1。两版读超时都限制为 250 ms。开关来自 [状态样例](fixtures/b/runtime_states.json)，L0 为假，L1 为真，故意让两次请求取相反值。

1. `build` 编译两个真实 JAR，用源文件摘要标识合成版本，提供一个人工指定的变更种子。冻结的 M1 生成图、切片和锚点。该步骤验证 M1 下游接口，未评估自动 diff。
2. [TypedJimple.java](src/cn/wu/m2/sym/TypedJimple.java) 从两份 JAR 分别提取带类型的语句，产生定义、运算、字段、调用、跳转、异常表。两个 JVM 隔离同名类。Soot 的关键转换选项与 M1 对齐。每种运算按 Java 类型分派，语句文本只用于同一性核对。
3. [machine.py](symexec/machine.py) 的 `Machine.run` 从锚点所属方法入口开始。调用 `positive` 后返回原调用点，第一次 `send` 记一次发送。执行 `read` 时枚举正常返回和模型允许的异常，按异常表顺序选择第一个兼容的处理器。读取超时走第一个 catch，EOF 走后面的 IOException 处理器。
4. [terms.py](symexec/terms.py) 将分支条件构造成 JSON AST，调用 Z3 做单侧剪枝。`ms = 250` 时，旧侧超时分支的 `ms < 5001` 成立，新侧则满足 `ms ≥ 1`。前者向外抛出异常，后者第二次调用 `send`。
5. 在 [路径摘要](fixtures/b/path_summaries.json) 搜索 `old-29-2` 与 `new-29-2`。依次看 `symbols`、`path_condition`、`observed_effects`、`injection_hooks` 与 `jimple_nodes`。节点编号只对相应输入图有效，其他构建可能不同。
6. A 侧将两条路径中的 `u_read_timeout_ms` 视为同一个量，给每版的 `z_io_0` 分别加上相同物理操作的约束。查看 [G0004 与实机结果](../../docs/evidence/m2/b-plan-transfer.json)。这里只将外部计划迁移到 C1，Demo 与 OkHttp 是两套不同的 JAR。

## 2　环境与运行

以下命令从仓库根目录运行。需要 Python 3.11+、JDK 17、PowerShell 7 和 z3-solver。本轮验证使用 Python 3.15、JDK 17.0.21.1、z3-solver 5.5.0.0。脚本优先用 `JAVA_HOME`，否则使用 PATH。`RECOVERY_ASSETS` 缺省为仓库下的 `.assets`。Soot 4.5.0 和 Gson 2.8.2 使用 [依赖锁](../../tools/dependency-lock.csv) 中的文件。

```powershell
python -m pip install z3-solver
python work/m1/prepare_b_assets.py --check
pwsh -NoProfile -File tools/m1.ps1 -Action Build
python work/m2/tests/b_example.py
python -m unittest discover -s work/m2/tests -p 'test_b*.py' -v
```

若缺少 M1 所需 JAR，可按 [M1 指南](../m1/B-GUIDE.md) 准备资产。实机测试还需要 A 侧、Harness 的全部锁定依赖和本机回环网络。先执行 `python work/harness/python/build.py`。缺 A 时跳过联合测试，缺 agent 时跳过实机测试，检查测试输出的 skipped 数。Java 编译产物写入临时目录。

### 用 A 分支直接消费已交付的样例

```powershell
python work/m2/solve_paths.py --path-summaries work/m2/fixtures/b/path_summaries.json --runtime-states work/m2/fixtures/b/runtime_states.json --no-fallback-enum --out work/m2/out/goals-b.json
```

### 从 M1 开始，经 A 入口自动调用 B

先运行 `b_example.py` 产生 `work/m2/out/b-example/`。样例 JAR 与 M1 文件同目录。A 的入口支持显式传 `--runtime-states`，B 可从环境变量读取模型。

```powershell
$env:M2_MODEL = 'work/m2/out/b-example/model.json'
python work/m2/solve_paths.py --program-analysis work/m2/out/b-example/program_analysis.json --runtime-states work/m2/out/b-example/runtime_states.json --no-fallback-enum --out work/m2/out/goals-auto.json
Remove-Item Env:M2_MODEL
```

使用 `--capture-case` 现场采集时，同时指定 `--capture-out`，这样 B 子进程可以读到本次快照。也可单独传入与分析产物匹配的 `--runtime-states`。A 入口可转交 `--model`、新旧 JAR 和四项基本预算。调整额外预算时请直接运行提取器，再把输出交给 A。不要把发布版快照拼到历史提交图上。

### 在两组历史提交上独立复验

本机需有两组提交和父提交的 Git 对象。`run_b_history.ps1` 默认读取资产目录中的 `work/upstream/okhttp-git`，可另传 `-History`。以下操作保留仓库中的冻结归档。

```powershell
pwsh -NoProfile -File work/m1/run_b_history.ps1 -Offline
python work/m2/tests/verify_b_history.py
python work/m2/extract_paths.py --program-analysis work/m1/out/b-history/fix/program_analysis.json.gz --max-paths-per-anchor 8 --max-terminal-paths 16 --max-steps-per-method 800 --out work/m2/out/fix-paths.json.gz
```

把 `fix` 改成 `introduce` 可单独导出另一组。`verify_b_history.py` 用同一套 B 代码执行两组并检查断言，默认生成 `work/m2/out/b-history.json`。本轮 JDK 17 构建的 JAR 与仓库里由 JDK 21 构建的冻结报告哈希不同。使用同批重建的图和 JAR，若不一致，程序以退出码 2 拒绝处理。

<a id="phase2"></a>

### B5–B8 实机复验

先按上文构建 M1、Harness 和两组历史提交。在仓库根目录运行下列命令。正常模式会采集新快照、调用 A 入口、检查坐标及输入哈希，并对每组去重后的计划做实机回放。

```powershell
python -m unittest discover -s work/m2/tests -p 'test_b_phase2.py' -v
python work/m2/tests/verify_b_phase2.py --out work/m2/out/phase2
```

输出的 `phase2.json` 包含两组实机记录，`gaps.json` 包含去重后的缺口及最短样例位置。各组的 `verified_goals.json` 仅回填实际执行的代表目标。需要比较改动时换一个 `--out` 目录，附加 `--snapshots work/m2/out/phase2` 复用原快照。已有同批求解产物时可用 `--reuse` 跳过采集和求解，仍会实际回放。复用外置快照时同时给出原 `--snapshots`。

只分析已有的 B5 及以后路径文件，可运行以下命令。单侧统计无需重复执行 Harness。

```powershell
python work/m2/audit_paths.py --sample introduce work/m2/out/phase2/introduce/path_summaries.generated.json --sample fix work/m2/out/phase2/fix/path_summaries.generated.json --out work/m2/out/phase2/audit.json
```

对照结果及给 A 的采样建议见[阶段二 B 侧记录](../../docs/evidence/m2/b-phase2.md)。

## 3　接口与扩展

| 参数 | 行为 |
|---|---|
| `--program-analysis`、`--out` | 必填。支持 UTF-8 JSON 和 gzip。M1 摘要哈希按实际输入文件字节计算 |
| `--old-jar`、`--new-jar` | 优先使用参数，其次读取 `M2_OLD_JAR`、`M2_NEW_JAR`，最后查找图文件旁的 `old.jar`、`new.jar` |
| `--old-classpath`、`--new-classpath` | 每侧一个由平台路径分隔符连接的列表，也可通过 `M2_OLD_CLASSPATH` 和 `M2_NEW_CLASSPATH` 传入。缺省按图中的依赖名到资产的 `work/jars` 目录查找 |
| `--lib-dir` | 存放 Soot 和 Gson 的目录，默认是资产下的 `work/m1/tools/lib` |
| `--runtime-states` | 可选。按版本、请求、尝试、阶段和字段来源查找。模型可进一步限制 `capture_location`。缺失或歧义会降低路径可信度 |
| `--model` 或 `M2_MODEL` | 可选的驱动与库适配说明，见 [model.json](fixtures/b/model.json)。只声明可控参数、字段、I/O 行为与动作，不填写预期版本差异 |
| `--max-sends`、`--max-call-depth`、`--max-paths-per-anchor`、`--smt-timeout-ms` | 缺省值依次为 3、4、200、2000 |
| `--max-visits`、`--max-path-steps`、`--max-steps-per-method`、`--max-terminal-paths` | 额外预算依次为每个方法位置 4 次、每路径 160 步、每根方法 3000 次状态展开、200 个终止状态。预算用尽保留诊断 |

### 模型写法

- `context` 指定 `logical / attempt / stage`。`contexts` 可以按完整方法签名覆盖。快照中的 `field_name` 使用从接收者出发的字段路径。`STATE` 变量保留 `field_path`，其 `origin` 附采样坐标，路径中显式加入取值约束，避免被旧版 A 以 L0 同名字段二次覆盖。对象 ID 不参与跨版本比较。
- `parameters` 使用 `类#方法名(JVM描述符)返回类型` 和从 0 开始的参数索引。`INPUT` 必须是驱动可设置的值，跨版本使用相同名字和单位。`STATE` 指向实际绑定，`FAULT_OUTCOME` 指向派生结果。字符串参数使用 `values` 限制范围，常量数组仅支持 `value` 给出的有限列表及常量下标。
- `calls` 按完整签名描述受信任的调用摘要。`effect` 可给出 `SEND_REQUEST`、`CALL_AUTHENTICATOR`、`RESOURCE_OP` 的具体属性。`event_only` 仅用于已确认无其他相关副作用的 void 调用。已知 getter 可用 `state`，常量摘要可用 `constant`。不同资源动作要分别标注，不能见到 close 就断言关闭了 socket。
- `fault.kind` 可取 `exception` 或 `status`。前者需要有限异常列表，后者产生 BV32 状态码。`hook` 显式给出逻辑请求、尝试序号、阶段和物理边界。静态候选与已执行路径上的注入点分别记录。没有驱动证据时，B 不把静态阶段猜成 L1 第一次请求。
- 只读零参方法可用 `receiver_field` 指定接收者字段。当前历史模型仅列出经字节码核对的四个 getter。专用摘要 `ssl_handshake_cause` 还要求故障接收者已通过类型守卫。外部输入、内部量和快照字段分开处理。
- `fault.exception_updates` 按具体异常类、字段路径声明异常发生后要写入的值，仅支持 `BOOL`、有符号 `BV32` 和 `BV64` 常量。例如 `{"java.net.SocketTimeoutException":{"enabled":{"sort":"BOOL","value":false}}}`。更新在查找处理器前生效，正常分支及其他异常分支保留各自的堆。历史模型未添加推测性的字段写入。
- 无 hook 的 RETRY 需要 `retry_evidence[old或new][锚点编号字符串]`。提供同侧 `jar_sha256`、锚点守卫节点 `guard`、`guard_passed=true`、`logical`、首次 `attempt` 和按发生顺序排列的 `agent_events`。同一 run、请求内须依次见到 SEND_REQ、RECOVER_EXCEPTION、返回 non-null 的 RECOVER_RESULT 和下一次 SEND_REQ。路径复核还要求守卫在该路径上且发送坐标一致。旧的两条发送记录与布尔标志不足以通过检查。调用方负责提供真实轨迹与守卫证据。
- 路径的 `path_issues` 记录代码、方法、单元序号、节点与来源，`fault_updates` 列出实际执行的模型写入。无注入点的多次发送另有 `retry_check`。缺证时保留原始发送动作并记录 `RETRY_CANDIDATE_REJECTED`。通过检查也不会自动生成物理注入点。以上字段均为新增的诊断信息。

## 4　怎么看一条 UNKNOWN

先检查 `exploration_status`，然后看 `paths[].cutoffs` 和 `sides.old/new.diagnostics`。用 `jimple_nodes` 回到 M1 同侧的 `graphs.*.nodes`，按顺序找到第一处缺失的状态或未知调用。`m1_anchor` 保留 M1 数字编号，`anchor_id` 额外加侧别，防止不同图的同号节点被 A 自动认作同一锚点。

直接守卫的 `direct_labels` 仅用于复核。条件按实际 CFG 分支累积，switch 的多个标签可以到同一目标。M1 给解析成功的直接调用也建立了备用 `DEPTH_CUTOFF_SUMMARY` 边，只有命中实际深度限制时才按截断传播。锚点整片上的限制与单条轨迹命中的限制分别记录。

已支持静态、特殊调用和可封闭分派的有界调用返回，布尔与 32/64 位位向量、局部赋值、部分字段读写、有限字符串和数组、有限异常层次与处理器顺序。开放分派、别名堆、反射、异步及并发、任意隐式异常、复杂数值转换和同一路径上的多个故障点尚未完整建模。未知调用会使已缓存字段失效，仅保留带诊断的探索。单侧 FEASIBLE 只对当前局部模型成立。跨版本联合求解、实际注入和业务断言需要分别验收。

## 5　重发、响应身份与截断的回归检查

从仓库根目录运行 `python -m unittest discover -s work/m2/tests -p 'test_b_path_semantics.py' -v`。其中联合求解用例需要同一仓库的 A 侧代码与样例。

### 重发序号

单条路径内的 `sends` 统计该局部执行发出的发送动作数，`attempt` 表示该逻辑请求的尝试序号。普通入口从 1 开始。模型可指定严格递增的正整数序号，后续省略时按上次序号加一。无效序号记录 `INVALID_SEND_ATTEMPT`，超过 `max_sends` 记录 `SEND_LIMIT`，两者都不会写入额外发送。

[OkHttp 历史模型](fixtures/okhttp_history_model.json) 的 `retry_on_return` 仅列出两个恢复入口。构造对象本身不产生发送动作。如果恢复入口返回模型指定类型的新对象，且局部路径尚未发送，则按唯一故障 hook 预测调用方下一次发送。缺少有效坐标时保留 `UNRESOLVED_RETRY`。返回 null 表示没有这次重发。

例如，L1 的首次请求已由调用方发出，故障坐标仍为 L1/1。恢复路径新增一次 POST，动作序号为 L1/2。联合求解中的局部发送增量 0 → 1 对应该驱动的服务端总请求数 1 → 2。该换算只适用于此前恰好发送一次的场景。发送预测需要按同一 logical 的实际请求记录核验。

### 同一响应重复读状态码

单路径只支持一个故障点。仅在接收者、getter、符号来源、发送序号和注入坐标一致时复用状态码。接收者按路径内动态分配位置或同一符号引用识别，局部别名可共享。新响应、跨次发送、未知调用使状态失效或无法确认接收者时，再次读取会以 `MULTIPLE_FAULT_SITES` 截断。不同版本的对象 ID 不参与判断。

### 静态范围与局部可行性

| 情形 | 该路径 | 锚点 |
|---|---|---|
| 仅有备用深度边，M1 未实际截断 | 按本次求解结果记录 | 备用边本身不限制覆盖 |
| 静态限制只在反向切片内 | 不向未经过相应节点的轨迹添加截断 | 记录 `M1_INCOMPLETE_PROPAGATED` |
| 轨迹经过受限节点，M2 在模型内执行成功 | 保留 M1 的 `cutoffs`，允许局部 `FEASIBLE` | 标为 `PARTIAL_BOUNDED` |
| M2 遇到未知调用、未支持的多故障点或执行界限 | 对尚未排除的路径标记 `UNKNOWN`，写入未知表达式 | 保留诊断 |
| 单侧求解器超时 | 记录 `TIMEOUT` 与 `SMT_TIMEOUT`，传递未知表达式 | 不得当作确认可达 |

反向切片与实际轨迹共同决定锚点的静态限制。路径上的调用可能位于锚点之后或进入另一个方法。检查 `cutoffs` 时，应同时查看路径的 `feasibility` 和锚点的 `exploration_status`。
