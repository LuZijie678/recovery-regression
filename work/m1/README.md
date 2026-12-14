# M1 静态分析

[仓库说明](../../README.md) 给出两个工具原型的运行入口。A 部分另提供 `change_set.py`，生成供 B 部分读取的 UTF-8 `change_set.json`。

联合分析的目标、两人交付与验收口径见 [M1 计划](../../docs/m1/M1-PLAN.md) 和 [接口契约](../../docs/m1/M1-CONTRACT.md)。既有的比较结果与工具限制见 [历史验收记录](../../docs/evidence/m1/tool-validation.md)。

## 生成 `change_set.json`

从仓库根目录运行，使用 PowerShell 7、Python 3.11 或更高版本和 JDK 17 或更高版本。

```powershell
./tools/m1.ps1 -Action Build
python work/m1/change_set.py `
  --old work/m1/fixtures/change-set-minimal/old `
  --new work/m1/fixtures/change-set-minimal/new `
  --output work/m1/out/fixture/change_set.json

python work/m1/test_change_set.py -v
```

有上游 Git 历史时，传 `--repo <路径>`，`--old` 和 `--new` 接受标签、分支、SHA 或 `^` 等 Git 表达式。工具将两侧引用解析为完整 SHA，直接提取各提交中的 Java blob，可在带有本地改动的工作区运行。省略 `--repo` 时，两侧参数为 UTF-8 源码目录，报告记录 Java 树摘要并诊断缺失的 Git 提交溯源。通过可重复的 `--old-classpath`、`--new-classpath` 参数给各侧补充解析签名所需的依赖。输入覆盖变化的 Java 文件。

`--old-jar`、`--new-jar` 给出工件，`--old-manifest`、`--new-manifest` 给出对应的 JSON 构建记录。每份记录包含 `commit_sha`、`jar_sha256`、`build_source`、`jdk` 和字符串列表 `adaptation`。目录模式需填写报告所用算法计算的 `source_tree_sha256`，`commit_sha` 为 `null`。工具核对 JAR 哈希及实际读取的提交或源码目录摘要，构建方式由记录提供。两组 OkHttp 的输入、离线构建命令及人工对照见 [M1 A 历史样本验收](../../docs/evidence/m1/diff-mapping.md)。

输出包含 `file_mappings`、`method_mappings` 和契约已有的 `changes`、`statement_mappings`、`diagnostics`。位置行和列均从 1 起算。源码行差异和 GumTree AST 共同约束变更位置。Javadoc、块注释和行注释用 `COMMENT` 标记。方法优先按类、方法名和 JVM 描述符匹配，描述符与其他重载的方法体证据冲突时报告 `METHOD_MAPPING_UNRESOLVED`。签名只增删一个参数且有唯一双向方法体证据时可跨签名匹配。类声明的相同文本以同类、同角色和唯一匹配为证据保留为对应节点。方法重命名时，相同方法体可作为 `MOVE_MAPPING_UNRESOLVED` 的候选证据。快照模式会识别唯一的字节相同文件搬迁，Git 模式还使用 Git 识别的重命名。

JDT 前端使用 Java 14 语法配置，检测到超出范围或语法解析失败时输出 `SOURCE_PARSE_FAILED`。局部类和匿名类按 JDT 源码先序推算 `$1/$2` 与 `$1LocalClass`（含嵌套类型与枚举常量匿名体）JVM 二进制名；提供同侧 JAR 时，结合类表与字节码元数据（行号范围、超类/接口、非构造器方法签名，过滤 `ACC_SYNTHETIC`）交叉校验并回填，JAR 中缺失对应类时保持未解析。匿名类与局部类的构造器及实例初始化不猜测捕获参数描述符。其余类型中，产生字节码的静态初始化定位到 `<clinit>()V`，实例初始化在有唯一直接执行的构造器时定位到对应的 `<init>`；如果有多个这样的构造器，保留 `<init>`、空描述符和诊断。

Git 模式用提交差异的增删行约束输出。`if` 同级语句可用唯一相同的条件建立对应。缺少语句或守卫上下文支持的 GumTree 候选会保留诊断，并从对应关系和双侧变更中排除。A 同时按侧输出 `IF_HEADER` / `STRUCTURAL_ONLY` 角色、`*_in_lambda`（Java 8 Lambda 体内标记）、多行声明/调用/返回语句的 `*_source_invocation`、语句范围 `*_enclosing_statement` 与间接种子提示 `*_seed_hint`，以及声明目标 `declaration_targets`（`METHOD_ENTRY`、`FIELD_ACCESS`、`LOCAL_DEFINITION`），字段语义见 [接口契约](../../docs/m1/M1-CONTRACT.md)。

## 运行 B 与 A+B 联调

从仓库根目录运行。已有两侧历史工件时，可以直接把 A 产生的 `change_set.json` 与同次构建的两个 JAR 交给 `work/m1/analyze_changes.py`。从源码或 Git 引用开始时，同一个入口会先运行 A。`--output` 接受 `.json` 或 `.json.gz`。每侧独立校验工件哈希，报告保留 A 的原始记录和诊断。

```powershell
python work/m1/prepare_b_assets.py
./tools/m1.ps1 -Action Build
python -m unittest discover -s work/m1 -p 'test_*.py' -v
./work/m1/run_b_history.ps1 -Pair both
python work/m1/verify_b_evidence.py --root work/m1/out/b-history
```

当前自动化测试共 **53 项**（A 侧 `test_change_set.py` 19 项 + B 侧 `test_program_analysis.py` 29 项 + B 扩展 `test_b_extensions.py` 5 项），间接种子核验逻辑在 `seed_evidence.py`。B 侧使用说明见 [B 模块使用与代码导读](B-GUIDE.md)；两组 OkHttp 历史归档与复核见 [历史验收记录](../../docs/evidence/m1/dependence-slicing.md)；跨库 42 个 Java 版本对的无特判盲测与 2026-12-12 种子定位复核（含剩余 36 侧说明）见 `build_library_snapshot.py`、`eval_blind_pairs.py` 与 [跨库盲测报告](../../docs/evidence/m1/blind-cross-library-20261209.md#未定位原因与处理建议)。
