# AB2 · Apache HttpClient 5 代理隧道复验

2026-12-25 · 基于 [recovery-regression 的 cbde819](https://github.com/LuZijie678/recovery-regression/commit/cbde819e8adc177998767c8e3b55273098d02242) · 本地验证完成，待双方在同一提交上复核。

**我们复现了代理拒绝 CONNECT 时两个版本处理响应的差异。** 在无凭据、代理保持连接且返回非空正文的场景中，5.1.2 提前关闭了响应流，再读时报错。5.1.3 能读完拒绝信息并显式断开端点。两版最终都释放了连接，本实验没有发现连接泄漏的证据。

**原模型的 6 个代表目标都触发了故障，却都预测错了旧版的操作顺序。** 加入真实采样、按状态码区分代理挑战、跟踪同一响应流的消费状态后，6 个代表目标全部命中。最终的 1,994 条可满足目标中，另有 1,988 条未执行。

[四轮结果](ab2.json) · [407 样例及原始事件](ab2-sample.json) · [403 采样快照](ab2-runtime-states.json) · [最终模型](ab2-model.json) · [复跑命令](../../../work/m2/README.md#ab2-apache-httpclient-5)

## 1. 以 407 为例看一次回放

在 [G0014 的事件记录](ab2-sample.json)中，从 `goal` 读取预测，在 `runs.old` 与 `runs.new` 各自核对 `server_events`、`agent_events` 和 `client`。路径为 `old-2677-3` 和 `new-2691-3`。对象编号只在同一次 JVM 运行内有效。

| 核对项 | [5.1.2 的 ConnectExec](https://github.com/apache/httpcomponents-client/blob/67fe69e17e5a4aab8db51ed74cbe8b4c0656e64e/httpclient5/src/main/java/org/apache/hc/client5/http/impl/classic/ConnectExec.java#L225-L260) | [5.1.3 的 ConnectExec](https://github.com/apache/httpcomponents-client/blob/64d662d831408a1c3f82707d97749b0e5bdfa00e/httpclient5/src/main/java/org/apache/hc/client5/http/impl/classic/ConnectExec.java#L225-L259) |
|---|---|---|
| 请求及响应 | 一次 CONNECT，同一响应两次读到 407 | 一次 CONNECT，同一响应两次读到 407 |
| 代理认证 | 收到 Basic 挑战，无可用凭据，没有重试 | 同左 |
| 响应正文 | `consume` 已关闭流，后续 `toString` 失败 | 此分支跳过提前消费，`toString` 读完正文 |
| 方法内完成的资源操作 | `consume_response_entity` | `disconnect_endpoint` |
| 客户端异常 | `StreamClosedException` | `ClientProtocolException`，包含代理拒绝信息 |
| 方法外清理 | 连接管理器释放一次，代理观察到连接关闭 | 连接管理器释放一次，代理观察到连接关闭 |

旧模型还预测旧版能执行后面的 `disconnectEndpoint`。重读响应流时抛出的异常阻止了这一步。外层清理依然执行。判定时只比较目标方法中已完成的操作，连接池释放和代理端的 EOF 或 RESET 作为独立证据。对象身份或完成事件缺失时记为 `INSUFFICIENT_OBSERVATION`。具体规则见[接口契约](../../m2/M2-CONTRACT.md)和[事件核对程序](../../../work/m2/hc5/trace.py)。

## 2. 哪项改动改变了结果

四轮均使用相同的两版 JAR、M1 图和预算。第一轮在核对提交及源码树后，将[模拟快照](../../../work/m2/fixtures/httpclient5_runtime_states.json)中的两项 JAR 哈希对齐到本次构建，复现[原有结果](cross-library-httpclient5-sat.json)。后三轮共用同一批真实 403 快照。模型列为 SHA-256 前 10 位，完整哈希和各计划判定见 [ab2.json](ab2.json)。

| 轮次与改动 | 模型 | 唯一缺口 | 单侧 UNKNOWN | 可行路径（旧 / 新） | 无共同注入点 | SAT | 双侧激活 | 命中 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| mock，模拟状态 | `c015f6944d` | 101 | 729 | 53 / 45 | 53,904 | 3,150 | 6/6 | 0/6 |
| captured，真实快照、来源及对象绑定 | `86b93c9920` | 104 | 763 | 53 / 45 | 70,404 | 3,150 | 6/6 | 0/6 |
| challenge，仅 407 进入代理挑战分支 | `493eeff5fb` | 104 | 763 | 76 / 64 | 81,492 | 2,970 | 6/6 | 0/6 |
| live，再加入同一实体消费后重读的语义 | `aa3c3359d0` | 104 | 763 | 60 / 64 | 77,268 | 1,994 | 6/6 | 6/6 |

- **采样**　A 在独立的 403 回放中采到旧版 21 项、新版 20 项。新版没有调用 `keepAlive`，保留 `STATE_LOCATION_UNOBSERVED`。库内部的 `exchangeId` 按状态处理。实际注入的状态码由求解器决定，403 只用于采样。
- **路径**　B 核对了响应、实体和底层流的身份。把 407 与 408、503 分开后，认证分支可以独立展开。加入流关闭规则后，旧版少了 16 条可继续执行的路径。前三轮的未命中均为 `MODEL_MISMATCH`。
- **剩余缺口**　单侧 UNKNOWN 增加 34 条，唯一缺口增加 3 项，涉及目标方法以外的 `execute`、`upgrade` 中的异常构造和 `getClass`。全部 124 条可行记录来自 `createTunnelToTarget`。单侧分析未确定的路径和联合求解的 UNKNOWN 分开统计。

## 3. 实际覆盖了多少

| 代理返回值 | 类别 | SAT | 收到请求时 | 读完请求体后 | 命中 |
|---|---|---:|---|---|---:|
| 407，带 Basic 挑战 | PROTOCOL_CHALLENGE | 714 | G0014 | G0015 | 2/2 |
| 408 | NETWORK_FAULT | 640 | G0006 | G0008 | 2/2 |
| 503 | NETWORK_FAULT | 640 | G0007 | G0009 | 2/2 |

每轮按状态码和注入边界选出 6 个代表计划，每个计划各跑旧、新两版。此次 CONNECT 没有请求体，两个逻辑边界在网络上的时机重合。因此这里覆盖了 **3 种响应场景**。最终 82,229 条候选中，77,268 条没有共同注入点，2,967 条为 UNSAT，1,994 条为 SAT，联合求解 UNKNOWN 和 TIMEOUT 都是 0。未使用枚举回退。已执行 SAT 的失败率为 0/6。

另做了两项对照，不计入 SAT 命中率。

- 407 改为 `Connection: close` 时，旧版显式断开同一端点两次，新版一次，连接管理器各释放一次。
- 停用 Agent，分别对三个状态码和两个版本运行，共 6 次。客户端结果、异常类型和消息均与启用 Agent 时一致。

## 4. 复跑与边界

在仓库根目录按 [README](../../../work/m2/README.md#ab2-apache-httpclient-5) 准备依赖和输入。可以独立构建 Apache 源码，也可以通过 `--from-m1` 读取已有的 M1 b1213 产物。此次两种方式得到的客户端 JAR、依赖和构建清单逐字节一致，M1 图解压后也一致。四轮求解统计和代表目标判定一致。压缩文件和带运行编号的实测快照可能有不同哈希。本文归档的是导入本地 M1 产物的结果。

```powershell
python -m unittest discover -s work/m2/tests -p 'test_ab2.py' -v
python work/m2/tests/verify_ab2.py --base work/m2/out/ab2-input --out work/m2/out/ab2
```

第一条使用已归档样例，第二条重新启动两版客户端。按 `ab2.json` 中的 `live.cases` 定位目标，核对 `live/events/<目标编号>.json` 和 `live/verified_goals.json.gz`。每轮 `gaps.json` 保留缺口明细。

- 运行环境为 JDK 17.0.21.1、Python 3.15.0、Z3 5.5.0、ASM 9.7、Gson 2.8.2。版本与依赖哈希见 `versions`。
- M1 状态为 `PARTIAL`，旧版 143 个锚点，新版 175 个。每个锚点至多 8 条路径，调用深度 4，发送上限 3，单次 SMT 超时 2 秒。该场景只观测到 L1 的第一次 CONNECT。
- 本机回环代理拒绝请求且不转发，响应正文为固定的 `proxy-refusal`。验证范围限于 classic 客户端、无凭据、单次 CONNECT 和定长流。携带凭据的重试、其他实体类型和异步客户端仍待验证。
- 本地回归通过 M1 53/53、M2 158/158，均无跳过。M2 包含 [18 项 AB2 测试](../../../work/m2/tests/test_ab2.py)。两组 OkHttp 历史对照仍分别复现 1 → 2 和 2 → 1 次请求。
