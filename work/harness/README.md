# harness：关卡 1 与关卡 2 的可跑脚手架

对应 `ALGORITHM-IMPLEMENTATION-v4.md` §10 的第 1、2 步：

1. 运行已提供的三案例复现，验证**版本加载、固定服务端、结果分类**；
2. 实现 **agent 记录与故障控制**，确认同一请求的阶段可在两个版本对应。

历史结论与实测数据见 [验收报告](../../docs/evidence/harness/ACCEPTANCE-step1-2.md)。本文件记录运行入口和实现依据。

## 目录

```text
harness/
  fault-server/src/cn/wu/faultsvr/   固定故障服务端（只依赖 JDK，零第三方库）
    FixedHttpServer.java             接受连接、读请求、按计划执行故障、记事件
    FaultPlan.java                   (logical, attempt) → 动作
    EventLog.java                    JSONL 事件日志
  instrumentation/src/cn/wu/agent/   记录 agent（premain + ASM）
    StageAgent.java                  hook 表驱动的类转换器
    Recorder.java                    与被测程序共用的记录入口
  hooks/okhttp-{2.7.5,3.2.0,3.3.0}.hooks   版本族 → 规范阶段名/判定取值的映射
  cases/v2/ cases/v3/                三案例驱动（v2 = com.squareup.okhttp，v3 = okhttp3）
  python/
    runner.py                        矩阵执行（案例 × 版本 × 正常/故障）
    result_analysis.py               §8.2 判定与结构性判据
    stage_align.py                   阶段对齐（关卡 2 的验收）
    run_all.py                       一键：编译 → 矩阵 → 分类 → 对齐
    build.py                         使用配置的 JDK 编译
    make_agent_jar.py                打包 agent（把 ASM 一起塞进 jar）
  build/                             编译产物（agent.jar、classes）
  runs/<时间戳>/                      每次运行的完整证据
```

## 术语：本目录说的「关卡 N」是什么

「关卡」是本目录自起的简称，v4 文档里没有这个词。它指的是 `ALGORITHM-IMPLEMENTATION-v4.md` §10
「建议开发目录与验收顺序」里那**七条编号步骤**，**不是** M1–M5 的模块编号：

| 关卡 | §10 第几步 | 做什么 | 对应模块 | 状态 |
|---|---|---|---|---|
| 1 | 第 1 步 | 三案例复现：版本加载、固定服务端、结果分类 | M5 的差分执行与分类（前置） | 通过 |
| 2 | 第 2 步 | agent 记录与故障控制；同一请求阶段可跨版本对应 | 执行观察（M2 的状态采样）+ 故障控制（M5 的注入） | 通过 |
| 3 | 第 3 步 | 实现 M1，人工检查若干自然 diff 的切片，确认未丢失未变更守卫 | **M1** | 两个工具原型已验收，待集成 |
| 4 | 第 4 步 | M2 的有限 Java 子集 + 三种故障配置，记录"求解成功但运行失败"的比例 | M2 | 未开始 |
| 5 | 第 5 步 | M3 的 JUnit4 检查 + M4 的有限编辑 | M3 / M4 | 未开始 |
| 6 | 第 6 步 | 接入 M5、缩减与全部错误分类 | M5 | 未开始 |
| 7 | 第 7 步 | 未参与开发的自然历史盲测，与简单故障枚举基线比较 | 实验 | 未开始 |

§10 的次序是**先搭外围基础设施、再进 M1**，所以第 1、2 步看起来"不像 M1/M2"，而像 M5 和 M2 的外围。
它和文档 §2 的 M1→M5 流程编号不是一回事，混用会绕晕——以后直接说「§10 第 3 步」或「M1」更省事。

## 跑法

```powershell
python work/harness/python/run_all.py
```

在仓库根目录运行。使用 Python 3.10+、JDK 17，依赖路径见 [主仓说明](../../README.md)。运行要求客户端能连接 `127.0.0.1` 上的本机测试服务。

产物：

- `runs/<ts>/summary.md`：关卡 1 的结果分类表；
- `runs/<ts>/align.md`：关卡 2 的阶段对齐表；
- `runs/<ts>/records/<案例>-<版本>-<条件>/`：`plan.txt`（故障计划）、`server.jsonl`（服务端事件）、
  `agent.jsonl`（客户端阶段事件）、`record.json`（合并后的单次运行记录）。

编译后单跑一个版本可在仓库根目录运行 `python work/harness/python/runner.py 3.2.0`。

## 几个设计决定

**固定服务端不依赖被测库。** `fault-server` 只用 `java.net.ServerSocket` 自己解析 HTTP/1.1，
编译时 classpath 里没有 okhttp/okio（可用 `python -c` 扫 class 常量池验证，实测 0 处引用）。
这样可以避免 v4 §8.1 说的“MockWebServer 随被测 OkHttp 一起升级”的混杂：两版面对的是同一份服务端实现。

**故障按 (logical, attempt) 定位，而不是按墙钟时间或全局第 N 个 socket。** 被测程序在发起业务请求前
声明 `logical` 并写进 `X-Logical` 头；重试复用同一个请求对象，头不变，服务端据此把同一次业务请求的
多次到达编号为 attempt 1、2、3。两版拿到的计划条目因此是同一条。

**阶段名是规范名，方法名按版本映射。** `hooks/*.hooks` 把各版本内部方法映射到
`NEW_STREAM / CONNECT / SEND_REQ / READ_RESP / RECOVER / FOLLOWUP`。3.3.0 的 `recover` 多了
`boolean routeException` 参数、2.x 的包名是 `com.squareup.okhttp`，这些差异都收敛在表里，
上层对齐逻辑不感知。**钩子没命中会写 `HOOK_MISSING`，对齐检查直接判失败**——表过期不能静默通过。

hook 表每行五个字段：`STAGE|mode|类名|方法名|描述符`，mode 三种：

| mode | 插在哪 | 记什么 | 典型用途 |
|---|---|---|---|
| `enter` | 方法入口 | 阶段事件，`SEND_REQ` 还负责数 attempt | 阶段链、跨版本对齐 |
| `exit` | 每个返回点 | boolean 记 `true/false`，引用类型记 `null/non-null` | `StreamAllocation.recover` 的可恢复判定、`HttpEngine.recover` 是否返回新引擎、`followUpRequest` 是否要补发 |
| `arg0` | 方法入口 | 第一个参数的类型 | `recover(IOException)` 收到的异常到底是什么类 |

**插桩只三个动作，不改控制流。** 入口压一个常量；`exit` 用 `DUP + SWAP` 保住返回值再取值；
`arg0` 读方法自身的局部变量槽。都不新增局部变量，`ClassWriter.COMPUTE_MAXS` 够用；
也不加 try/catch，避免动 StackMapTable（异常出口目前由驱动记录的最终结果补上）。

attempt 序号由 agent 自己数 `SEND_REQ`，服务端独立数到达次数，两边都不参考对方，计数一致才有意义。

## 三个踩过的环境坑

1. **中文路径不能进 `-javaagent` 选项串。** `-javaagent:jar=out=<路径>` 里的路径会被 JVM 按平台编码
   解码，`E:/课题2/...` 变成乱码目录，文件写进一个“影子目录”，看起来像 agent 没生效。
   现在所有传给 agent 的路径都走 `%TEMP%/wu-harness/...`（纯 ASCII），跑完再由 Python 搬回工作区。
   这个坑值得记住：它不是权限问题，报错也没有。
2. **okhttp 3.2.0 在 JDK17 上初始化即抛 `InaccessibleObjectException`**，因为它反射读
   `sun.security.ssl` 的私有字段。加 `--add-opens java.base/sun.security.ssl=ALL-UNNAMED` 解决。
   这是“历史依赖要在适配的 JDK 里跑”的具体例子，不是被测代码的缺陷。
3. **agent jar 不能带 `module-info.class`。** 把 ASM 解压进 agent 目录时带进了 ASM 的 module-info，
   jar 变成模块化 jar，`Premain-Class` 静默不执行。`make_agent_jar.py` 用 zipfile 逐条拷贝，
   跳过 `module-info` 与 `META-INF`。

## 加一个案例

1. 在 `cases/v2`、`cases/v3` 各写一个 `main`：`args[0]=端口`、`args[1]=normal|fault`，
   请求前调 `Recorder.beginCall("L1")`，结束打印 `===RESULT===` / `outcome=` / `reason=` / `detail=`；
2. 在 `runner.py` 的 `CASES` 里加一项：类名、两种模式下的计划文本、`expected_faults`（预期在哪次请求上执行什么故障）；
3. 跑 `run_all.py`。分类与对齐自动带上新案例。

## 还没做

- 重复次数与版本次序交替（v4 §8.1 要求正式实验前固定），当前每个组合只跑一次；
- 断言适用性（M3）与变更意图判据，当前 `summary.md` 只到“断言判据”，`confirmed_regression` 是候选；
- 服务端阶段粒度只有“请求体读完 / 响应体发送中”两级，`407`、`408` 等尚不能区分“响应首字节前”的细粒度；
- 只覆盖同步 HTTP/1.1 的前四个物理操作（扣留、关闭、截断、返回状态），连接阶段故障（C2）只能由客户端侧手段制造。
