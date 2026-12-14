# B 模块使用与代码导读

B 回答两个问题。给定 A 标出的某条代码变更，哪些调用或异常出口可能受影响？选定其中一个调用后，哪些判断和变量定义决定它能否执行、会收到什么值？第一个问题从变更沿依赖边向前走，第二个问题从调用沿依赖边向后走。同一份报告分别回答旧版和新版的这两个问题。

## 第一次看结果

在仓库根目录的 PowerShell 7 中运行。读取已归档报告只需 Python 3.11 或更高版本。

```powershell
python work/m1/verify_b_evidence.py
python work/m1/review_anchor.py docs/evidence/m1/b-history/fix/program_analysis.json.gz --side new --exact-method 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;ZLokio/Sink;)Lokhttp3/internal/http/HttpEngine;' --line 361 --change c28
```

第二条命令查的是修复后 `HttpEngine.recover` 第 361 行的 `close()`。先看 `FORWARD c28`。新版 `StreamAllocation.recover` 第 319 行的条件影响本方法的返回，再经调用点影响 `HttpEngine.recover` 第 353 行的判断。再看 `BACKWARD` 下列出的条件，第 357 行读取的 `client.retryOnConnectionFailure()` 也控制 `close()`。这个开关在 Git 补丁中没有改动。单看改动行会漏掉它。打印的守卫还可能来自调用者，以及计算调用结果时展开的被调用方法，方法名能帮助区分它们。

## 在 Windows 上构建

1. 在 VS Code 中打开含 `tools/m1.ps1`、`work/m1` 和 `.git` 的项目根目录。新建 PowerShell 7 终端。运行 `git rev-parse --show-toplevel` 可以确认当前位置。
2. 用 `python --version`、`pwsh --version` 和 `javac -version` 检查 Python 3.11+、PowerShell 7 和 JDK 17。工具优先使用 `JAVA_HOME`，其次使用资产目录下的 `tools/jdk17`。如果 `javac` 在 PATH 且指向你的真实 JDK 17 的 bin 目录，可用下列命令设定当前终端。若输出为启动器或快捷入口，请将 `JAVA_HOME` 直接设为 D 盘实际的 JDK 根目录。
3. 运行构建和测试。默认依赖落在本仓库的 `.assets`。使用共享资产目录时，通过 `RECOVERY_ASSETS` 配置。下载脚本逐个核对仓库锁定的 SHA-256，重复运行会复用已校验文件。

```powershell
$env:JAVA_HOME = Split-Path (Split-Path (Get-Command javac).Source)
& "$env:JAVA_HOME/bin/java.exe" -version
python work/m1/prepare_b_assets.py
./tools/m1.ps1 -Action Build
python -m unittest discover -s work/m1 -p 'test_*.py' -v
```

`Build` 分别用 GumTree 和 Soot 的类路径编译两组 Java 类，写到 `work/m1/out/classes`。B 使用锁定的 Soot 4.5.0 all JAR，Python 只用标准库。依赖齐备后可用 `python work/m1/prepare_b_assets.py --check` 离线校验。使用历史归档的四个 JAR 的重建方式和实际哈希见验收记录。

## 两种输入方式

**已有 A 的交接产物。** 下面以修复组为例。先向 A 取得同次运行生成的 `change_set.json`、`old.jar`、`new.jar`。若目录不同，只改 `$inDir`。两侧依赖分别传入，避免一侧的类在另一侧意外生效。

```powershell
$inDir = 'work/m1/out/okhttp-fix'
$assets = if ($env:RECOVERY_ASSETS) { $env:RECOVERY_ASSETS } else { '.assets' }
$okio = Join-Path $assets 'work/jars/okio-1.6.0.jar'
python work/m1/analyze_changes.py --change-set "$inDir/change_set.json" `
  --old-jar "$inDir/old.jar" --new-jar "$inDir/new.jar" `
  --old-classpath $okio --new-classpath $okio `
  --old-hooks work/harness/hooks/okhttp-3.2.0.hooks `
  --new-hooks work/harness/hooks/okhttp-3.3.0-early.hooks `
  --depth 1 --output work/m1/out/b-from-a/program_analysis.json
```

**从两组 Git 提交独立复现。** 脚本定位上游提交和直接父提交，构建带行号的 JAR 和清单，再生成 `change_set.json` 供 B 读取。用 `-Offline` 要求上游对象来自本地，或用 `-History` 指定已有的 OkHttp Git 仓库。

```powershell
./work/m1/run_b_history.ps1 -Pair both
python work/m1/verify_b_evidence.py --root work/m1/out/b-history `
  --history .assets/work/upstream/okhttp-git --artifacts --compare-archive
```

使用自定义上游仓库时，将验证命令的 `--history` 指向同一位置。直接运行 `python work/m1/verify_b_evidence.py` 可检查版本化报告中的映射、图和切片引用，无需 JDK。

每组默认输出到 `work/m1/out/b-history/introduce/` 或 `fix/`，包括两侧 JAR、构建清单、`change_set.json` 和压缩报告。可用 `-OutputRoot` 指定独立输出目录，用 `-Pair introduce` 或 `-Pair fix` 单跑一组。用 `-Archive` 在验收通过后替换所选组的仓库归档。验收使用深度 1。

验证器默认 `--mode archive`。可用 `--mode result` 检查新结果，用 `--baseline` 指定同一规则下的参考报告目录，核对两侧锚点数和诊断类别。审查锚点时，`--exact-method` 接受包含 JVM 描述符的完整方法标识。

## 对照工作流读代码

| 阶段 | 文件和入口 | 如何理解或检验 |
|---|---|---|
| 0　原型基线 | `src/cn/wu/m1/soot/SootMin.java` | 原型按类和方法名输出单方法文本。从仓库根 README 的 Soot 示例运行，或查阅 `docs/evidence/m1/reports/`。 |
| 1　加载字节码、生成 Jimple | `JimpleGraph.run`、`method` | 每侧启动一个 JVM，目标类必须位于该侧被校验的 JAR。Jimple 把嵌套表达式分成临时变量定义、条件跳转和调用。一行源码可以产生多条单元。关闭会吞掉局部赋值的 Jimple 优化，以便保留源码锚点。 |
| 2　异常 CFG | `JimpleGraph.method` | 用 Soot 的 `ExceptionalUnitGraph` 取正常、分支及异常后继。记录 if 的两个结果、switch 的 case/default、异常表、捕获点与未捕获出口。正常返回也有独立出口。 |
| 3　受限调用关系 | `JimpleGraph.call`、`dependence.Graph.link_calls` | 用二进制类名、方法名与完整 JVM 描述符区分重载。直接调用解析到具体目标，虚调用枚举选定接收类的可能实现。每个调用点同时保存声明目标、解析方式、候选目标与有方法体的目标。 |
| 4　语句级 PDG | `Graph.add_method`、`control_dependences` | Soot 的 reaching definitions 连接局部变量定义与使用。在含异常边的 CFG 上用后支配关系计算控制依赖。字段按声明签名、数组按一个可能别名集合做保守分析。 |
| 5　定位 A 的锚点 | `analyze_changes.locate` | 用版本侧、类、方法、描述符、源码行（或形参索引）匹配；支持 `IF_HEADER_EXCLUDES_HANDLER` 排除同源码行 `@caughtexception` 处理器、`LAMBDA_SYNTHETIC` 定位 Java 8 `lambda$*` 合成方法、`BYTECODE_INVOCATION` 按字节码调用行补齐多行声明/调用/返回语句，以及无直接 Jimple 时的 `declaration_targets`（`METHOD_ENTRY` / `FIELD_ACCESS` / `LOCAL_DEFINITION`）。ADD 取新侧，DELETE 取旧侧，UPDATE/MOVE 取各个可用侧。COMMENT 继续出现在报告中。未能映射时查看对应的 `change_id` 或 `mapping_index` 诊断。 |
| 6　变更驱动切片 | `Graph.walk`、`slice_anchors`、`witness` | 先对每个变更做前向搜索，再对每个命中的调用、逸出 throw 或方法异常出口独立做后向搜索。调用点栈用于匹配进入和返回。每个变更到锚点保存一条可逐边复核的证据。 |
| 7　阶段和交接 | `stages`、`analyze_side`、`main` | 每侧先匹配手工 hook 的入口、返回或首形参。无规则时调用 `recovery_stages.infer_stages` 提取候选。阶段按规范名和模式对照。报告将节点、变更、阶段和诊断关联，再写入同目录临时文件并替换输出。 |

**如何理解控制依赖。** 设判断节点有两条后继路径，一条去执行 `send`，另一条绕过它，则 `send` 的执行受这个判断控制。实现为每个节点反复求“从该点走向出口必经的节点集合”，即后支配集合。若某个节点后支配判断的一个后继，却不严格后支配判断本身，就建立控制依赖。多个返回和异常终止共用计算用的虚拟出口。不能到达任何出口的区域会单独标记。

**如何理解跨方法。** 假设两处代码都调用 `policy(n)`。搜索由第一处进入时会记住其调用点，返回时检查调用点是否相同，防止拼出“从第一处进入、从第二处返回”的伪路径。若起点本来就在 `policy` 内，则每个已解析的调用者都可能受影响。实参定义可以连接到相应形参；方法返回连到原调用点的 `CALL_OUTCOME`，再连向调用方使用返回值的语句。调用点本身与其结果各有编号。字段依赖还保留同一直接调用两端可达到的写入和读取。

第 5 步还会通过 [seed_evidence.py](seed_evidence.py) 核验构造调用、跳转守卫和空值使用点。多行语句可按 `ENCLOSING_STATEMENT` 回退，无初值或以 `null` 初始化的局部声明可按变量绑定追溯后续赋值。构造调用和常量经临时变量复制时，检查复制链及最终写入的局部变量，详见[接口契约](../../docs/m1/M1-CONTRACT.md)。

## 按字段读 program_analysis

| 字段 | 读法 |
|---|---|
| `old_version / new_version` | A 给出的提交、工件哈希、JDK 与构建来源。`graphs[side].actual_jar_sha256` 是 B 重算的哈希。 |
| `changes / statement_mappings` | A 的原记录加 `old_jimple / new_jimple` 数组。用侧内编号索引 `graphs.old.nodes` 或 `graphs.new.nodes`。同一行的多个候选全部保留。 |
| `graphs[side].nodes / methods` | `method` 为“类#方法名+JVM 描述符”。真实 Jimple 单元含 `unit_index`、`text` 和可用的 `line / bytecode_offset`。ENTRY、NORMAL_EXIT、EXCEPTION_EXIT、CALL_OUTCOME 是辅助节点。 |
| `cfg_edges / branches / traps` | CFG 边为 `[起点, 终点, 种类]`。分支表补充判断结果或 case 值。异常表为 `[方法, 起点, 终点, 处理器, 异常类型]`，保护区间左闭右开。Soot 的异常 CFG 包含保守的处理器前驱；实际可抛语句到捕获点另用 CAUGHT_VALUE 表示。 |
| `pdg_edges / calls` | 依赖边从影响者指向被影响者。`DATA_LOCAL` 表示局部变量定义到使用，`CONTROL` 表示控制依赖。跨方法边的第 4 项是调用点编号。读取 `calls` 可区分声明目标和实际展开的目标。 |
| `affected_calls` | `side + anchor` 唯一定位本报告中的锚点。`forward_evidence[cid].seed` 是变更种子，`edges` 是本侧 PDG 的边索引。`backward_slice` 是该锚点的节点集合，`guards` 是其中的条件或 switch 单元。对调用同时考察调用点和调用结果。`guard_details` 给出各端口的守卫、分支目标和直接控制标签。 |
| `stage_candidates / stage_comparison` | `stage_candidate_indices` 索引全报告的阶段候选。精确匹配可回看 hook 文件和行号，启发式候选可查看 `match_basis / evidence`。比较项按 stage 与 mode 给出双侧候选集合，重载保留多项。 |
| `status / diagnostics` | 先看总状态，再看侧状态。`OK` 表示声明范围内完成；`PARTIAL` 有可审阅结果和覆盖缺口；`FAILED` 表示该侧或两侧分析失败。两侧均失败时入口返回 1，无法读取有效输入时返回 2。生成了部分报告时返回 0，方便批量归档。 |

节点和边的编号只在当前报告、当前版本内有效。跨报告复查时按提交、类、方法描述符和源码位置重新定位。

## 分析范围与排错

- **范围。** 从 A 的代码位置、语句映射及本侧 hook 涉及的类出发，默认还会在同一 JAR 中自动扩展一跳。通过 `--owner-limit 8 --owner-node-limit 4000 --owner-edge-limit 20000` 调整每侧增量预算。用 `--owner-limit 0` 关闭自动扩展。可重复传 `--old-owner` 或 `--new-owner` 纳入其他调用者或接收类。每侧可重复传 `--old-classpath` 或 `--new-classpath` 提供符号解析所需的依赖。
- **保守近似。** 入口会影响整个被调用方法。一个参数变化也可能使分析保留多个语句。字段处理采用弱更新，可能混合同名字段的不同实例；数组采用统一的可能别名集合。跨多个间接调用、兄弟调用、并发、反射或第三方方法的堆副作用覆盖有限。Lambda 创建点记录实现句柄。能从实际接口调用唯一回溯到本方法内的创建点时，沿 `lambda_factory` 核对捕获量和实现方法。其他动态调用仍可能未解析。未展开调用的输入与结果之间有 `UNKNOWN_CALL_SUMMARY`，涉及的结果保留 `CALL_TARGET_INCOMPLETE`；已解析直接调用在跨方法边触达 `DEPTH_LIMIT` 时由 `DEPTH_CUTOFF_SUMMARY` 维持调用点与 `CALL_OUTCOME` 的过程内连通，避免后向切片只留结果节点而丢失调用点及局部守卫。正常结果与异常完成在调用的结果节点合流，可能扩大切片。JVM 通用后台错误集合不单独作为每一条指令的异常出口。
- **没有源码行。** `SOURCE_LINE_UNMAPPED` 表示该方法没有这一行的 Jimple 标签。常见原因有调试信息缺失、编译器或前端合并语句（如未读初值、不可达分支、纯注解/声明节点）以及无匹配回退的语法结构；多行实参/链式调用与前导注解行号偏移现已支持通过 `BYTECODE_INVOCATION`、`seed_evidence.py` 与 `ENCLOSING_STATEMENT` 补齐。先核对同次 JAR，随后可用 `javap -p -s -l -classpath <jar> <类名>` 检查方法描述符及行号表。一般保留同一行候选。A 对独占一行的 if 条件头提供源码角色后，B 可从含判断的候选中排除经异常表确认的捕获入口。原始候选仍可复核。
- **工件混用。** `ARTIFACT_HASH_MISMATCH` 会让该侧停止。应取与 A 的报告配套的 JAR，或用同一组新构建的清单和 JAR 重跑 A+B。缺少 Git 溯源时可以调试，报告会携带 `VERSION_PROVENANCE_UNAVAILABLE`。
- **阶段映射。** `CONNECT` 的候选边界为 `during_connect`；`READ_RESP` 可提示 `after_request_body_read`、`during_response_body` 两个服务端候选。其他匹配的 hook 可有阶段但无具体边界。候选来自匹配 hook 在该锚点切片中出现，或锚点有该已解析调用目标。运行时序号 `logical / attempt`、故障动作和因果顺序由 harness 核对。缺少 hook 时，`HEURISTIC_CANDIDATE` 标识基于 JDK 调用、捕获入口或处理器回到原调用的静态推断。无关联时可见 `NO_CORRESPONDENCE`。字段及限制见 [M1 契约](../../docs/m1/M1-CONTRACT.md)。
- **验收职责。** B 的受控与历史检查可自动重跑。A、B 应对同一份归档交叉审核提交/JAR、源码变更和守卫，再按 M1 计划合并。后续路径条件求解和业务回归判定使用下游里程碑的证据。

## 查看单个调用的守卫

先从仓库根目录运行下面的命令。直接读归档只需 Python 3.11 或更高版本。

```powershell
python work/m1/review_anchor.py docs/evidence/m1/b-history/fix/program_analysis.json.gz `
  --side new --exact-method 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;ZLokio/Sink;)Lokhttp3/internal/http/HttpEngine;' `
  --line 361 --change c28
```

先读 `DIRECT control of call site`。这里的第 357 行通过一条控制依赖边连到第 361 行的调用。再读 `OUTCOME only`，其中第 418、421、425 行位于 `close()` 内部，属于调用结果侧。最后读 `BOTH ports`，其中列出从调用点和调用结果都能反向追到的判断。调用点切片也会追踪参数和接收者的依赖，因此其中的守卫不能一概解释为调用执行的必要条件。旧归档缺少分组字段时，命令仍可展示原有守卫列表。
