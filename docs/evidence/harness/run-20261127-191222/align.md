# 关卡 2 阶段对齐报告（run 20261127-191222）

## 1. 钩子健康度（版本加载验证）

| 运行 | 命中 | 缺失 | 结论 |
|---|---|---|---|
| C1-2.7.5-normal | 15 | 0 | OK |
| C1-2.7.5-fault | 15 | 0 | OK |
| C1-3.2.0-normal | 11 | 0 | OK |
| C1-3.2.0-fault | 11 | 0 | OK |
| C1-3.3.0-normal | 10 | 0 | OK |
| C1-3.3.0-fault | 10 | 0 | OK |
| C2-2.7.5-normal | 15 | 0 | OK |
| C2-2.7.5-fault | 15 | 0 | OK |
| C2-3.2.0-normal | 11 | 0 | OK |
| C2-3.2.0-fault | 11 | 0 | OK |
| C2-3.3.0-normal | 10 | 0 | OK |
| C2-3.3.0-fault | 10 | 0 | OK |
| C3-2.7.5-normal | 15 | 0 | OK |
| C3-2.7.5-fault | 15 | 0 | OK |
| C3-3.2.0-normal | 11 | 0 | OK |
| C3-3.2.0-fault | 11 | 0 | OK |
| C3-3.3.0-normal | 10 | 0 | OK |
| C3-3.3.0-fault | 10 | 0 | OK |

## 2. 同一 logical 的两侧计数与因果

| 运行 | logical | 客户端发送 | 其中到达服务端 | 服务端到达 | 结论 |
|---|---|---|---|---|---|
| C1-2.7.5-normal | L0 | 1 | 1 | 1 | aligned |
| C1-2.7.5-normal | L1 | 1 | 1 | 1 | aligned |
| C1-2.7.5-fault | L0 | 1 | 1 | 1 | aligned |
| C1-2.7.5-fault | L1 | 1 | 1 | 1 | aligned |
| C1-3.2.0-normal | L0 | 1 | 1 | 1 | aligned |
| C1-3.2.0-normal | L1 | 1 | 1 | 1 | aligned |
| C1-3.2.0-fault | L0 | 1 | 1 | 1 | aligned |
| C1-3.2.0-fault | L1 | 2 | 2 | 2 | aligned |
| C1-3.3.0-normal | L0 | 1 | 1 | 1 | aligned |
| C1-3.3.0-normal | L1 | 1 | 1 | 1 | aligned |
| C1-3.3.0-fault | L0 | 1 | 1 | 1 | aligned |
| C1-3.3.0-fault | L1 | 1 | 1 | 1 | aligned |
| C2-2.7.5-normal | L1 | 1 | 1 | 1 | aligned |
| C2-2.7.5-fault | L1 | 2 | 1 | 1 | aligned |
| C2-3.2.0-normal | L1 | 1 | 1 | 1 | aligned |
| C2-3.2.0-fault | L1 | 2 | 1 | 1 | aligned |
| C2-3.3.0-normal | L1 | 1 | 1 | 1 | aligned |
| C2-3.3.0-fault | L1 | 2 | 1 | 1 | aligned |
| C3-2.7.5-normal | L1 | 1 | 1 | 1 | aligned |
| C3-2.7.5-fault | L1 | 1 | 1 | 1 | aligned |
| C3-3.2.0-normal | L1 | 1 | 1 | 1 | aligned |
| C3-3.2.0-fault | L1 | 2 | 2 | 2 | aligned |
| C3-3.3.0-normal | L1 | 1 | 1 | 1 | aligned |
| C3-3.3.0-fault | L1 | 2 | 2 | 2 | aligned |

## 3. 判定取值（同一处判定实际返回了什么）

| 运行 | logical | 第k次 | 收到的异常 | StreamAllocation 判定 | recover 返回 | followUp 返回 |
|---|---|---|---|---|---|---|
| C1-2.7.5-fault | L0 | 1 | - | - | - | null |
| C1-2.7.5-fault | L1 | 1 | SocketTimeoutException | false | null | - |
| C1-3.2.0-fault | L0 | 1 | - | - | - | null |
| C1-3.2.0-fault | L1 | 1 | SocketTimeoutException | true | non-null | - |
| C1-3.2.0-fault | L1 | 2 | - | - | - | null |
| C1-3.3.0-fault | L0 | 1 | - | - | - | null |
| C1-3.3.0-fault | L1 | 1 | SocketTimeoutException | - | null | - |
| C2-2.7.5-fault | L1 | 1 | RouteException | true | non-null | - |
| C2-2.7.5-fault | L1 | 2 | - | - | - | null |
| C2-3.2.0-fault | L1 | 1 | SocketTimeoutException | true | non-null | - |
| C2-3.2.0-fault | L1 | 2 | - | - | - | null |
| C2-3.3.0-fault | L1 | 1 | SocketTimeoutException | - | non-null | - |
| C2-3.3.0-fault | L1 | 2 | - | - | - | null |
| C3-2.7.5-fault | L1 | 1 | - | - | - | null |
| C3-3.2.0-fault | L1 | 1 | - | - | - | non-null |
| C3-3.2.0-fault | L1 | 2 | - | - | - | null |
| C3-3.3.0-fault | L1 | 1 | - | - | - | non-null |
| C3-3.3.0-fault | L1 | 2 | - | - | - | null |

读法：同一案例、同一次发送、拿到的异常类型相同，判定值不同 —— 差异因此可以归到守卫语义上，而不是"环境不一样"。

## 4. 注入点坐标（服务端实际执行的故障落在哪个阶段）

| 运行 | logical | 服务端第几次到达 | 执行动作 | 阶段边界 | 客户端发送序号 |
|---|---|---|---|---|---|
| C1-2.7.5-fault | L0 | 1 | normal(200) | after_request_body_read | #1 |
| C1-2.7.5-fault | L1 | 1 | withhold(3000ms) | after_request_body_read | #1 |
| C1-3.2.0-fault | L0 | 1 | normal(200) | after_request_body_read | #1 |
| C1-3.2.0-fault | L1 | 1 | withhold(3000ms) | after_request_body_read | #1 |
| C1-3.2.0-fault | L1 | 2 | normal(200) | after_request_body_read | #2 |
| C1-3.3.0-fault | L0 | 1 | normal(200) | after_request_body_read | #1 |
| C1-3.3.0-fault | L1 | 1 | withhold(3000ms) | after_request_body_read | #1 |
| C2-2.7.5-fault | L1 | 1 | normal(200) | after_request_body_read | #2 |
| C2-3.2.0-fault | L1 | 1 | normal(200) | after_request_body_read | #2 |
| C2-3.3.0-fault | L1 | 1 | normal(200) | after_request_body_read | #2 |
| C3-2.7.5-fault | L1 | 1 | status(408) | after_request_body_read | #1 |
| C3-3.2.0-fault | L1 | 1 | status(408) | after_request_body_read | #1 |
| C3-3.2.0-fault | L1 | 2 | normal(200) | after_request_body_read | #2 |
| C3-3.3.0-fault | L1 | 1 | status(408) | after_request_body_read | #1 |
| C3-3.3.0-fault | L1 | 2 | normal(200) | after_request_body_read | #2 |

## 5. 跨版本阶段链（故障条件）：同一请求第 k 次发送走到哪些阶段

### C1

| 版本 | logical | 第1次 | 第2次 | 第3次 |
|---|---|---|---|---|
| 2.7.5 | L0 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - | - |
| 2.7.5 | L1 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→RECOVER→RECOVER_EXCEPTION→SA_RECOVER_DECISION→RECOVER_RESULT | - | - |
| 3.2.0 | L0 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - | - |
| 3.2.0 | L1 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→RECOVER→RECOVER_EXCEPTION→SA_RECOVER_DECISION→RECOVER_RESULT | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - |
| 3.3.0 | L0 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - | - |
| 3.3.0 | L1 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→RECOVER→RECOVER_EXCEPTION→RECOVER_RESULT | - | - |

### C2

| 版本 | logical | 第1次 | 第2次 | 第3次 |
|---|---|---|---|---|
| 2.7.5 | L1 | SEND_REQ→CONNECT→NEW_STREAM→RECOVER→RECOVER_EXCEPTION→SA_RECOVER_DECISION→RECOVER_RESULT | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - |
| 3.2.0 | L1 | SEND_REQ→CONNECT→NEW_STREAM→RECOVER→RECOVER_EXCEPTION→SA_RECOVER_DECISION→RECOVER_RESULT | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - |
| 3.3.0 | L1 | SEND_REQ→CONNECT→NEW_STREAM→RECOVER→RECOVER_EXCEPTION→RECOVER_RESULT | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - |

### C3

| 版本 | logical | 第1次 | 第2次 | 第3次 |
|---|---|---|---|---|
| 2.7.5 | L1 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - | - |
| 3.2.0 | L1 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - |
| 3.3.0 | L1 | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | SEND_REQ→CONNECT→NEW_STREAM→READ_RESP→FOLLOWUP→FOLLOWUP_RESULT | - |

## 汇总：18/18 个运行通过阶段对齐

对齐成立的含义：在坐标 (logical, attempt, stage) 上两个版本说的是同一件事，因此故障注入配置可以跨版本复用。它只保证「注入位置可比」，不保证两版行为相同——行为不同正是要检测的对象。

client_side_only 表示该 logical 的发送没有到达服务端（连接阶段就失败），这类故障只能由客户端侧手段制造（如自定义 Dns + 黑洞地址），服务端型故障注入对它无定义——这正是 C2 与 C1/C3 的区别。
