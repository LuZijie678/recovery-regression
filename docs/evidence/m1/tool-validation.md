# M1 工具链最小验证（Soot 4.5.0 + GumTree 3.0.0）

目的：在写 M1 之前，先确认这两个工具能在这个工作区里跑起来，并且**输出能被人工核对**。
不是 M1 的实现，是 M1 的地基验收。

## 目录

```
work/m1/
├─ tools/lib/          依赖 jar（21 个，见下）
├─ tools/*.cp          由 build.sh 生成的 classpath 文本，run-*.sh 读它
├─ src/cn/wu/m1/gt/    GumTreeMin.java   AST diff -> 按方法归并的变更集
├─ src/cn/wu/m1/soot/  SootMin.java      Jimple -> CFG -> 切片 -> PDG
├─ out/                编译产物
├─ report/             每次运行的 UTF-8 报告
├─ build.sh            编译两个示例
├─ run-gumtree.sh      跑 GumTree 示例
└─ run-soot.sh         跑 Soot 示例
```

## 用法

```bash
cd E:/课题2/work/m1
bash build.sh

# AST diff：旧版文件、新版文件、报告路径、[关注的方法名...]
bash run-gumtree.sh \
  E:/课题2/work/upstream/okhttp-BEFORE-c9ad163/okhttp/src/main/java/okhttp3/internal/http/StreamAllocation.java \
  E:/课题2/work/upstream/okhttp-AFTER-51e4e398/okhttp/src/main/java/okhttp3/internal/http/StreamAllocation.java \
  report/gumtree-2394.txt recover isRecoverable

# 字节码分析：类路径（分号分隔）、全限定类名、方法名、[报告路径]
bash run-soot.sh \
  "E:/课题2/work/jars/okhttp-2.7.5.jar;E:/课题2/work/jars/okio-1.6.0.jar" \
  com.squareup.okhttp.internal.http.StreamAllocation isRecoverable \
  report/soot-275-isRecoverable.txt
```

**报告一律写文件，不打印到控制台。** Windows 控制台是 GBK、Git Bash 捕获是 UTF-8，
中文在两边都对不齐，直接 println 必然乱码（见"坑"第 2 条）。

## 依赖从哪来

`tools/lib/` 里 21 个 jar 全部来自 Maven Central（`repo1.maven.org`，本机可直连，无需 VPN）。
其中 `jdt-core` 及其 Eclipse 平台依赖、`simmetrics-core`、`fastutil`、`gson`、`jgrapht`
是 `gumtree-core-3.0.0.pom` 里声明的 `runtime` 范围依赖 —— 编译不需要，**一跑就 ClassNotFound**。

| jar | 为什么需要 |
|---|---|
| `soot-4.5.0-all.jar` | Soot 全量包，Jimple/CFG/PDG |
| `gumtree-core-3.0.0.jar` | 树匹配、编辑脚本 |
| `gumtree-gen.jdt-3.0.0.jar` | JDT 前端（Java 源码 -> AST） |
| `jdt-core-3.26.0.jar` | JDT 解析器本体 |
| `org.eclipse.{core.runtime,core.resources,core.jobs,core.contenttype,osgi,text}-*.jar`<br>`org.eclipse.equinox.{common,preferences,registry}-*.jar`<br>`org.osgi.service.prefs-1.1.2.jar` | `ASTParser` 初始化时要摸这些（`IAdaptable`、`IResource`、`BackingStoreException`…） |
| `classindex-3.10.jar` | GumTree 用注解索引注册 matcher |
| `fastutil-core-8.5.19.jar` | matcher 内部用的集合 |
| `simmetrics-core-3.2.3.jar` | `ZsMatcher`（Zhang-Shasha 编辑距离）算 label 相似度 |
| `guava-33.2.1-jre.jar` + `failureaccess-1.0.2.jar` | **simmetrics 3.2.3 自己依赖的**，GumTree 的 pom 没写 |
| `gson-2.8.2.jar`、`jgrapht-core-1.5.1.jar` | 导出/图算法，本示例未触发但补齐了 |

注意 `simmetrics` 的坐标是 `com.github.mpkorstanje:simmetrics-core`，**不是** `org.simmetrics`
（`org/simmetrics/` 在中央仓库是 404，包名却确实是 `org.simmetrics`，很容易找错）。

## 已验收的结果

### 1. GumTree：变更方法集 vs 真实补丁（5/5 对齐）

对修复提交对 `c9ad163 -> 51e4e398` 的 5 个文件逐个跑，结果与 `fix-51e4e398.patch` 的 hunk 完全对应：

| 文件 | 补丁 hunk 落在 | GumTree 报出的变更方法 |
|---|---|---|
| `StreamAllocation.java` | `recover`、`isRecoverable` | `isRecoverable` 7 处（签名 `[1] -> [2]`）、`recover` 4 处（`[2] -> [3]`） |
| `HttpEngine.java` | `sendRequest` 的 javadoc、`recover` 两个重载 | `recover` 30 处（`[1,2] -> [2,3]`）、`sendRequest` 2 处 |
| `RealCall.java` | `getResponse` 两个 catch | `getResponse` 2 处 |
| `HttpURLConnectionImpl.java` | `execute` 两处 | `execute` 2 处 |
| `CallTest.java` | 新增 `readTimeoutFails`、改 `connectTimeoutsAttemptsAlternateRoute` | 两个方法都报出（128 / 12 处） |

报告：`report/gt-*.txt`。

### 2. Soot：三版本判定逻辑，8~24 条 Jimple 看清守卫怎么变

同一段意图（`isRecoverable`）在三个版本里的 Jimple 关键差异：

| 版本 | 位置 | `InterruptedIOException` 分支 |
|---|---|---|
| 2.7.5 | `com.squareup.okhttp.internal.http.StreamAllocation.isRecoverable(IOException)` | `L359 return 0` —— 中断/超时一律不重试 |
| 3.2.0 | `okhttp3.internal.http.StreamAllocation.isRecoverable(IOException)` | `L336 $z5 = r0 instanceof SocketTimeoutException; return $z5` —— 读超时也重试 |
| 3.3.0 | `okhttp3.internal.http.HttpEngine.isRecoverable(IOException, boolean)` | `L398 $z5 = instanceof SocketTimeoutException; if $z5==0 ->0; if z6==0 ->0; else 1` —— 只有 `routeException` 为真才重试 |

报告：`report/soot-275-isRecoverable.txt`、`soot-320-isRecoverable.txt`、`soot-330-isRecoverable.txt`。

**结论：回归的机制在字节码层面是可读、可验证的**，不是靠读源码猜的。

### 3. PDG 后向切片确实会裁剪

`isRecoverable`（3.2.0，19 条语句）对 5 个 `return` 分别做后向切片：

| 锚点 | 切片语句数 |
|---|---|
| `L330 return 0`（ProtocolException 分支） | 5 |
| `L336 return $z5`（读超时分支） | 8 |
| `L345 return 0`（CertificateException 分支） | 12 |
| `L350 return 0`（SSLPeerUnverified 分支） | 14 |
| `L356 return 1`（兜底） | 14 |

`L336` 那条切出来正好是 6 条语句：`ProtocolException` 判断、`InterruptedIOException` 判断、
`SocketTimeoutException` 判断和 return —— 也就是这次回归真正涉及的那一小段。
全部锚点并集的语句数 = 19（等于方法全部），说明「多锚点并集」没有裁剪力，**必须按单个锚点切**。

## 踩过的坑（都是会静默出错的）

1. **`javac` 默认用 GBK 读源码**。源码是 UTF-8 时，中文字符串和含中文的路径常量会在编译期就变成乱码
   （`E:\课题2` -> `E:\璇鹃2`），运行时表现为"文件找不到"。`build.sh` 里强制 `-encoding UTF-8`。
2. **控制台编码**：`System.out` 按 `sun.stdout.encoding`（本机 GBK）编码，而 CI/管道捕获按 UTF-8 解码。
   `-Dsun.stdout.encoding=UTF-8` 和 `-Dstdout.encoding=UTF-8` 在 JDK17 上都**被忽略**。
   唯一稳的办法是自己 `new PrintStream(..., "UTF-8")` 写文件。
3. **Soot 的 `set_soot_modulepath` 会吃掉 `set_soot_classpath`**。设了 modulepath 后
   `Scene.getSootClassPath()` 只剩 `<jmods>;VIRTUAL_FS_FOR_JDK`，自己的 jar 全丢，类变成 phantom（方法数 0）。
   正解：**不设 modulepath**，只用 `set_prepend_classpath(true)`，Soot 会自己挂上 `VIRTUAL_FS_FOR_JDK` 读基本类。
4. **`pdg.getPDGNode(Unit)` 永远返回 null**。PDG 的 `obj2pdgNode` 只索引到基本块，必须先
   `blockOf(blockGraph, unit)` 再传 `Block`。
5. **`pdg.getBackDependets()` 基本是空的**。Soot 只把依赖边存在主导者一侧（`m_dependents`），
   正向可达能覆盖全图，反向一个都走不出来。后向切片必须自己建反向索引。
6. **`Local.getUseBoxes()` 是空的**。变量本身不是"使用盒子"，数据依赖闭包必须直接
   `defs.getDefsOfAt(local, useSite)`，否则闭包恒为空。
7. **GumTree 的 MethodDeclaration 没有 label**，而且它的 `pos` 从 javadoc 开头算起。
   "截到第一个 `(` 取最后标识符"会被 javadoc 里的 `{@link #recover(IOException)}` 骗到
   （`sendRequest` 被判成 `recover`）。正确做法：取 MethodDeclaration 的直接子节点里第一个 `SimpleName`。
8. **`<文件级>` 会出现固定的假动作**：每个文件都有 4 组「`Modifier`/`TYPE_DECLARATION_KIND`/`SimpleName`
   在类声明行上 delete+insert」，而类声明那行文本完全没变（已逐字核对）。
   M1 必须加归一化：同位置、同类型、同 label 的 delete+insert 对要抵消。
9. **分组键不能用行号**：同一方法在新旧两侧行号通常不同，会被拆成两组；
   用「方法名+参数个数」又会在"插入一个参数"时撞车（旧 `recover/2` 撞新 `recover/2`）。
   按方法名分组，参数个数只作附注。
10. **`-J-Duser.language=en`**：不然 javac 的中文报错在 GBK 控制台里就是乱码，等于没有报错信息。

## 下一步（M1 正题）

现在两个工具各自能跑、输出能人工核对。把它们串成闭环还差三步：

1. 用 GumTree 的变更方法集去**选方法**（已有），再用 Soot 对**同名的旧/新方法**各切一次片，
   取「切片差集」= 这次提交在控制流/数据流上真正动了什么。
2. 把切片里的语句映射到 M2 的故障注入点（`SameInjectionPoint` 的 `(logical, attempt, boundary)` 坐标），
   回答"这条被改的守卫，能不能被我们造的故障条件触发到"。
3. 用 `3b44fa37`（引入回归）与 `51e4e398`（修复）两个提交分别跑一遍，验证流程能同时定位
   "哪一行被破坏"和"哪一行被修回"，而不是只对修复提交事后解释。
