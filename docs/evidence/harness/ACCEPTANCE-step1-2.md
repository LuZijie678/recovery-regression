# 关卡 1–2 验收报告

日期：2026-11-27　运行目录：`runs/20261127-191222`（可用 `python/run_all.py` 复现）

对应 v4 §10 的前两步：

1. 先运行已提供的三案例复现，验证版本加载、固定服务端及结果分类；
2. 实现 agent 记录与故障控制，确认同一请求的阶段可在两个版本对应。

---

## 0. 结论

| 关卡 | 结论 | 依据 |
|---|---|---|
| 1 三案例复现 | 通过 | 3 案例 × 3 版本 × {正常, 故障} = 18 次执行全部有效；结果与自然历史记录逐条一致，并含一个“不该报”的对照案例 |
| 2 agent 记录与故障控制 | 通过 | 18/18 运行的阶段对齐成立；三案例的行为分歧都被定位到具体阶段上，不是笼统的“行为不同” |

附带产出：**SameInjectionPoint 的第一版可操作定义**（见 §3），agent.md 缺口 4 从“无法判定”变成“可判定、可失败”。

---

## 1. 关卡 1

### 1.1 三件事分别怎么验的

**版本加载。** 每个版本独立 JVM，`-cp` 只放该版 jar + 对应 okio；记录 JAR 哈希（下表）。
agent 的阶段映射表在该 JVM 内逐条解析，命中/缺失都写事件——缺失即判失败，不允许“表过期但静默通过”。

| 版本族 | JAR | 字节 | SHA-256（前 32） |
|---|---|---|---|
| 2.7.5 (+okio 1.6.0) | `work/jars/okhttp-2.7.5.jar` | 331034 | `88ac9fd1bb51f82bcc664cc1eb9c225c` |
| 3.2.0 (+okio 1.7.0) | `work/jars/okhttp-3.2.0.jar` | 335509 | `a41cdb7b024c56436a21e38f00b4d12e` |
| 3.3.0 (+okio 1.7.0) | `harness/lib/okhttp-3.3.0.jar` | 343528 | `31d2b24f05b0fcd89688c4e409c92d8a` |

**固定服务端。** `fault-server` 只用 `java.net.ServerSocket` 手写 HTTP/1.1，编译期与运行期 classpath 都没有
okhttp/okio（扫 class 常量池：0 处引用）。两版跑的是同一份服务端实现、同一份故障计划文本，
差别只在客户端 jar。这是 v4 §8.1 要的“避免 MockWebServer 随被测 OkHttp 一起升级”的混杂。

**结果分类。** 分三层，不合并：① 客户端断言结果（PASS/FAIL + 理由）；② 服务端事件（故障是否真的执行、
执行在第几次请求上）；③ 结构性证据（同一 logical 的非幂等请求是否被发了两次、请求体是否相同）。
分类器按 §8.2 落表，注入未生效或客户端超时一律记 `invalid_execution`，不计入业务结论。

### 1.2 实测结果

| 案例 | 版本 | 正常条件 | 故障条件 | 故障下的断言理由 |
|---|---|---|---|---|
| C1 POST 读超时是否重发 | 2.7.5 | PASS | **PASS** | `read_timeout_surfaced_no_resend` |
| | 3.2.0 | PASS | **FAIL** | `request_resent_after_read_timeout` |
| | 3.3.0 | PASS | **PASS** | `read_timeout_surfaced_no_resend` |
| C2 连接超时换路由（对照） | 2.7.5 / 3.2.0 / 3.3.0 | PASS | **PASS / PASS / PASS** | `alternate_route_used_and_succeeded` |
| C3 408 后是否重发 POST | 2.7.5 | PASS | **PASS** | `408_returned_to_caller` |
| | 3.2.0 | PASS | **FAIL** | `post_resent_after_408` |
| | 3.3.0 | PASS | **FAIL** | `post_resent_after_408` |

§8.2 判定（`summary.md`）：

| 案例 | 旧→新 | 旧 | 新 | 结论 | 新版服务端重复 POST |
|---|---|---|---|---|---|
| C1 | 2.7.5→3.2.0 | PASS | FAIL | confirmed_regression | L1×2，同体 |
| C1 | 3.2.0→3.3.0 | FAIL | PASS | possible_fix | 无 |
| C1 | 2.7.5→3.3.0 | PASS | PASS | no_regression_observed | 无 |
| C2 | 三组 | PASS | PASS | no_regression_observed | 无 |
| C3 | 2.7.5→3.2.0 | PASS | FAIL | confirmed_regression | L1×2，同体 |
| C3 | 3.2.0→3.3.0 | FAIL | FAIL | both_fail_compare_reasons | L1×2，同体 |

### 1.3 与自然历史的一致性

- C1 与 #2394 / 报告者 gist 一致：2.7.5 抛 `InterruptedIOException`；3.2.0 重发后拿到第三个响应；
  3.3.0 恢复测试要求的行为。服务端日志给出直接证据：同一 `logical=L1`、同一 `body_md5`
  的 POST 到达两次（`withhold(3000ms)` → 重发 → `normal(200)`）。
- C2 与 #1736 的方向一致：连接阶段超时可以换下一条路由，三版都成功。它是**必须不被报成回归**的对照，
  当前分类器给的是 `no_regression_observed`。
- C3 对应 3.x 的 408 处理（`8595234596`，“Handle 408 responses by retrying the request”），
  2.7.5 的 `followUpRequest` 没有 `HTTP_CLIENT_TIMEOUT` 分支，3.2.0/3.3.0 有。

代码位置（用于后续 M1 对照）：

| 版本 | 位置 | 关键守卫 |
|---|---|---|
| 2.7.5 | `StreamAllocation.java:351-360` | `if (e instanceof InterruptedIOException) return false;`（行 358） |
| 2.7.5 | `StreamAllocation.java:334` | `if (streamCount == 1) return false;`（非复用连接不重试） |
| 3.2.0 | `StreamAllocation.java:327-337` | 两处守卫被并成 `return e instanceof SocketTimeoutException;`（行 336） |
| 3.3.0 | `HttpEngine.java:389-399` | `return e instanceof SocketTimeoutException && routeException;`（行 398） |
| 3.2.0 / 3.3.0 | `HttpEngine.java:945 / 998` | 408 重发的注释：“Modern browsers also repeat the request (even non-idempotent ones.)” |

---

## 2. 关卡 2

### 2.1 阶段词表（规范名）

| 阶段 | 含义 | 2.7.5 | 3.2.0 | 3.3.0 |
|---|---|---|---|---|
| `LIB_CALL` | 公共 API 进入 | `Call.execute` | `RealCall.execute` | `RealCall.execute` |
| `NEW_STREAM` | 取连接/建流 | `StreamAllocation.newStream` | 同 | 同 |
| `CONNECT` | 建连（含换路由） | `HttpEngine.connect` | 同 | 同 |
| `SEND_REQ` | 发送请求（一次发送的起点） | `HttpEngine.sendRequest` | 同 | 同 |
| `READ_RESP` | 读响应 | `HttpEngine.readResponse` | 同 | 同 |
| `RECOVER` | IO/路由异常后的可恢复判定 | `HttpEngine.recover` ×3 | `recover` ×2 | `recover(IOException,boolean[,Sink])` |
| `FOLLOWUP` | 状态码决定的补发/重定向 | `HttpEngine.followUpRequest` | 同 | 同 |

方法名与包名逐版不同，全部收敛在 `hooks/*.hooks` 里；上层只认规范名。

除阶段之外还记录"判定取到了什么"（2026-11-27 补）：

| 事件 | 插桩方式 | 取值 | 用途 |
|---|---|---|---|
| `RECOVER_EXCEPTION` | 方法入口读第一个参数 | 异常类名 | 确认两版面对的是同一种异常 |
| `SA_RECOVER_DECISION` | `StreamAllocation.recover` 返回点 | `true/false` | 可恢复判定的直接结果（2.7.5、3.2.0 有此阶段） |
| `RECOVER_RESULT` | `HttpEngine.recover` 返回点 | `null/non-null` | 是否产出重试用的新引擎 |
| `FOLLOWUP_RESULT` | `followUpRequest` 返回点 | `null/non-null` | 是否要补发（408 等） |

### 2.2 对齐规则

- 被测程序在发起业务请求前 `Recorder.beginCall("L1")`，并把同一个值写进 `X-Logical` 头；
- **attempt 由两侧各自独立数**：客户端数 `SEND_REQ` 的第 k 次，服务端数同一 logical 的第 k 次到达；
- 只有进到 `READ_RESP` 的发送才可能有服务端对应物；连接阶段就失败的发送记 `client_side_only`；
- 三件事分开判：钩子是否全命中、计数是否一致、是否满足因果（服务端收到不早于客户端发出）。

### 2.3 结果

18/18 运行对齐；三版钩子命中数 8（3.x）/ 9（2.7.5），缺失 0。

第 1 次发送的阶段链（故障条件）：

| 案例 | 2.7.5 | 3.2.0 | 3.3.0 |
|---|---|---|---|
| C1 `L1` | `SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→RECOVER`，无第 2 次 | 同前，**多出第 2 次** `SEND_REQ→…→READ_RESP` | 同 2.7.5 |
| C2 `L1` | `SEND_REQ→CONNECT→NEW_STREAM→RECOVER`（无 `READ_RESP`），第 2 次成功 | 同 | 同 |
| C3 `L1` | `SEND_REQ→…→READ_RESP→FOLLOWUP`，无第 2 次 | 同前，**多出第 2 次** | 同 3.2.0 |

这就是关卡 2 要的“同一请求的阶段可在两个版本对应”的具体形态：
**分歧不在“有没有走某个阶段”，而在同一个阶段（`RECOVER` / `FOLLOWUP`）之后的走向不同。**
C1 的 `RECOVER` 在 2.7.5 与 3.2.0 上都被调用，之后一个不再发送、一个继续发送；
C3 的 `FOLLOWUP` 三版都调用，2.7.5 拿着 408 返回给调用方，3.x 重发。

### 2.3.1 判定取值：差异的归因证据

同一案例、同一次发送、收到的异常类型相同，判定值不同——这才说明差异来自守卫语义，而不是环境不同。

| 案例 | 版本 | 第k次 | 收到的异常 | SA 判定 | recover 返回 | followUp 返回 |
|---|---|---|---|---|---|---|
| C1（发送后读超时） | 2.7.5 | 1 | `SocketTimeoutException` | `false` | `null` | - |
| | 3.2.0 | 1 | `SocketTimeoutException` | `true` | `non-null` | - |
| | 3.3.0 | 1 | `SocketTimeoutException` | 该版无此阶段 | `null` | - |
| C2（连接阶段超时） | 2.7.5 | 1 | `RouteException` | `true` | `non-null` | - |
| | 3.2.0 | 1 | `SocketTimeoutException` | `true` | `non-null` | - |
| C3（408） | 2.7.5 | 1 | - | - | - | `null` |
| | 3.2.0 | 1 | - | - | - | `non-null` |

两个顺带发现：

1. **C2 里 2.7.5 的 `recover` 参数是 `RouteException`，3.x 是 `SocketTimeoutException`。** 同一语义（连接阶段失败），参数形态不同：2.7.5 用包装类型，3.x 拆成"IOException + boolean routeException"。所以跨版本对应**不能以参数类型为准**，只能以阶段名为准——这正是 hooks 表存在的理由。
2. **C1 里三版收到的异常完全相同**，唯一变化的是判定值。差异被钉在守卫上，不是我换了故障参数造出来的。

### 2.4 C2 为什么是 `client_side_only`

C2 的故障是“首条路由连接超时”，请求根本没到服务端，`SEND_REQ` 之后没有 `READ_RESP`。
这类注入点只能由客户端侧手段制造（自定义 `Dns` + `TEST-NET-1` 黑洞地址），服务端型故障对它无定义。
把它记成 `client_side_only` 而不是“计数不一致”，是为了不把“这类故障我造不出来”混进“两版对不上”。

---

## 3. SameInjectionPoint 的第一版定义（补 agent.md 缺口 4）

注入点坐标：**(logical 业务请求, attempt 第几次发送, boundary 阶段边界)**。

| 物理操作 | 可注入的 boundary | 由谁执行 |
|---|---|---|
| 扣留响应 | `after_request_body_read`（响应首字节前） | 固定服务端 |
| 关闭连接 | `after_request_body_read` | 固定服务端 |
| 截断响应 | `during_response_body` | 固定服务端 |
| 返回协议状态 407/408/503 | `after_request_body_read` | 固定服务端 |
| 连接阶段故障 | `during_connect`（`SEND_REQ` 后无 `READ_RESP`） | 只能客户端侧（Dns/地址/代理） |

判定为 `NO_CORRESPONDENCE`（独立类别，不与 UNSAT 合并）的条件：

1. 某版本该 logical 的已到达发送次数与服务端到达次数不等；
2. 服务端记录的时间早于客户端发送时间且超出容差（因果不成立）；
3. 钩子表有 `HOOK_MISSING`（说明该版本的方法映射过期，阶段名不可信）。

**这一版定义的能力边界**：它保证“注入位置可比”，不保证“两版同一个阶段是同一个逻辑操作”。
后者目前靠 hooks 表人工声明（例如把 3.3.0 的 `recover(IOException,boolean)` 与 2.7.5 的
`recover(IOException,Sink)` 都命名为 `RECOVER`），还没有自动的语句级对应——那是 M1（GumTree + Soot）的工作。

---

## 4. 还没做到、以及会怎么错

1. **每个组合只跑一次，未做重复与版本次序交替**（v4 §8.1 要求实验前固定）。当前结果是“可复现”，不是“统计稳定”。
2. **只到断言判据，没做断言适用性与意图判据。** C3 的 `confirmed_regression` 就是现成的误报样本：
   源码注释明说 408 重发是照浏览器行为有意为之，按 agent.md 的意图判据应降级为“行为差异”。
   这说明分类器现在会把“有意变更”报成回归——缺口 3 未解决。
3. **服务端阶段粒度只有两级**（请求体读完 / 响应体发送中），区分不了“响应首字节前”和“读完请求体后立刻”。
4. **C1/C3 的驱动是我按 gist 与 2.x 契约重建的**，不是原始 MockWebServer 测试。固定服务端替换了
   “服务端行为”这一外部条件，这是有意的实验设计；但要写进论文时必须说明驱动来源，不能声称直接复用了上游测试。
5. **3.3.0 的 jar 来自 Maven Central**（工作区只有 3.3.0 源码包），未与 tag 源码核对哈希。
   行为上与源码一致（C1 通过、C3 仍重发），但严格说这是间接证据。
6. 3.2.0 在 JDK17 上需要 `--add-opens java.base/sun.security.ssl=ALL-UNNAMED` 才能初始化。
   这是环境适配，不是被测代码缺陷，但在“构建/环境失败不计作业务 FAIL”的分类里要留痕。
7. **agent 记录深度仍不足一个层级。** 现在有阶段序列 + 判定取值（异常类型、守卫布尔值、返回值 null 性），
   但 §3 要求的“相关字段”与“断言记录”还没有：切片需要的字段值（如 `streamCount`、`retryOnConnectionFailure`）
   没有采，JUnit 断言也没有登记。异常出口靠驱动记录的最终结果补，不是在库内捕获的。

---

## 5. 复现

```bash
# 从主仓根目录运行
python work/harness/python/run_all.py
```

主仓根目录下的产物位于 `work/harness/runs/<ts>/`。其中 `summary.md` 汇总关卡 1，`align.md` 汇总关卡 2，`records/*/` 保存原始证据。记录里的 `agent.jsonl` 和 `hooks.txt` 以该次用例的运行目录为基准。
