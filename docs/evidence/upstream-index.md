# OkHttp #2394 源码与证据材料包

获取时间：2026-11-26（当晚开启 VPN 后补齐 issue 原文与提交历史）。
来源：`github.com/square/okhttp`。`codeload` / `.patch` / `api.github.com` 均可直连；`git clone` 全程约 20KB/s，本地仓库未拉取，改用 API 拉提交历史（见下）。

## 目录清单

| 路径 | 内容 | 体积 |
|---|---|---|
| `okhttp-parent-2.7.5/` | tag 2.7.5 完整源码（含 main/test/mockwebserver） | 3.2M / 303 文件 |
| `okhttp-parent-3.2.0/` | tag 3.2.0 完整源码 | 3.4M / 315 文件 |
| `okhttp-parent-3.3.0/` | tag 3.3.0 完整源码 | 3.5M / 320 文件 |
| `okhttp-BEFORE-c9ad163/` | 修复提交的**直接父提交** c9ad163 快照 | 3.4M |
| `okhttp-AFTER-51e4e398/` | 修复提交 51e4e398 快照 | 3.4M |
| `extra/okhttp-parent-3.0.0-RC1/` | tag 3.0.0-RC1 快照（确认 bug 起点） | 3.3M |
| `fix-51e4e398.patch` | 修复提交 diff（5 文件，+45/−16） | 9.7K |
| `fix-3b44fa3-introduce.patch` | **引入回归**的提交 diff（12 文件） | 27K |
| `extra/fix-d8213e8156.patch` | 2016-06 的**第三次**修复（流式请求体不重试） | 17K |
| `gist-2a1b6ad…txt` / `gist-5785e6d…txt` | 报告者的 2.7 / 3.2 复现测试原文 | 各 1.8K |
| `gh-api/issue-2394.md` | issue 正文 + **全部 13 条评论**（含报告者测试说明） | 4.2K |
| `gh-api/issue-1736.md` `-2443.md` `-2473.md` | 被修的那个 bug / 读超时异常 / 父提交的 merge PR | 0.5–2.7K |
| `gh-api/history-key-files.md` | 三个关键文件的**完整提交历史**（2015-11 ~ 2016-07） | 5.7K |
| `gh-api/*.json` | 上述内容的原始 JSON，可复查 | 约 250K |
| `okhttp-git/` | **本地 git 仓库**：144 个 tag、6560 个提交的完整历史，blob 按需下载 | 3.8M |

`okhttp-BEFORE-c9ad163` 与 `okhttp-AFTER-51e4e398` 逐文件比较，差异**恰好**是 patch 里的那 5 个文件。

## 时间线（已用提交历史核实，日期取 author date；committer date 可能晚 1–2 天）

| 日期 | 事件 |
|---|---|
| 2015-11-28 | `c358656c87` StreamAllocation 这个类诞生（第一版 new stream allocation model） |
| 2015-12-16 | `c9a89876de` 包名 `com.squareup.okhttp` → `okhttp3`。**此后 2.x 路径再无改动**，2.7.5 的判定逻辑就此定型 |
| 2015-12-20 | `3b44fa3767` **引入回归**（为修 #1736）。把两个 `isRecoverable` 重载合并，删两条守卫 |
| 2015-12-31 | `c64e3426a3` Don't do health checks on brand new connections |
| 2016-01-30 | `8595234596` Handle 408 responses by retrying the request（另一条扩大重试的路径，改的是 followUp 而非 recover） |
| 2016-03-09 | issue #2394 开，标签 `bug` |
| 2016-04-13 | `51e4e3984` **修复** #2394（+45/−16），只恢复第一条守卫 |
| 2016-05-24 | 发布 3.3.0，CHANGELOG 仅写 "Fix: Improve recovery from failed routes." |
| 2016-06-22 | `d8213e8156` **第三次改动**：Don't retry streamed HTTP request bodies |
| 2016-06-26 | `e3b3180f9c` Split HttpEngine into 3 interceptors —— 逻辑迁往 `RetryAndFollowUpInterceptor` |

同一个判定逻辑在三个版本里换了三次住处：2.7.5 / 3.2.0 在 `StreamAllocation`，3.3.0 已上移 `HttpEngine`，之后又被拆进拦截器。纯按文件名对应会跟丢。

## 回归的机制（两处守卫被删，只补回一处）

`3b44fa3767` 合并时采用了「Route 版本」的宽松规则，于是丢掉：

1. `isRecoverable(IOException)` 里的 `if (e instanceof InterruptedIOException) return false;`
   —— 2.7.5 中「中断/超时一律不重试」，3.0–3.2 变成 `return e instanceof SocketTimeoutException`（读超时也重试）。
2. `recover(IOException, Sink)` 里的 `if (streamCount == 1) return false;`
   —— 非复用连接上的 IO 异常不重试。**这条至今没有回来**。

`51e4e3984` 的做法是加 `boolean routeException` 参数，由 `RealCall` 的两个 catch 分支给定：
`RouteException`（连接阶段失败，请求未发出）→ `true`；普通 `IOException`（请求可能已发出）→ `false`。判定改为 `SocketTimeoutException && routeException`。

## 三版判定代码位置

| 版本 | 位置 | `InterruptedIOException` 分支 |
|---|---|---|
| 2.7.5 | `com/squareup/okhttp/internal/http/StreamAllocation.java:351` 起两个重载 | IO 版 `return false`；Route 版 `return ioe instanceof SocketTimeoutException` |
| 3.0.0-RC1 / 3.2.0 | `okhttp3/internal/http/StreamAllocation.java:327`（RC1 为 327，3.2.0 同为 327） | `return e instanceof SocketTimeoutException` |
| 3.3.0 | `okhttp3/internal/http/HttpEngine.java:389` | `return e instanceof SocketTimeoutException && routeException` |
| 51e4e398 当时 | `StreamAllocation.recover` + `isRecoverable(e, routeException)` | 同上语义，但仍在 `StreamAllocation` |

## 复现测试

报告者两个 gist 是独立文件（包名 `com.example.mydemoapp`），只依赖 JUnit4 + `mockwebserver`。
形态：先发一次 POST 填充连接池 → 第二次同 POST 配 `SocketPolicy.NO_RESPONSE` → `readTimeout(250ms)` → 断言抛 `InterruptedIOException`。
3.2 上该断言失败（重发后取得第三个响应），2.7.5 上通过。

`CallTest.java` 一侧的改编：
- 3.2.0：`connectTimeoutsAttemptsAlternateRoute`（null server 场景，断言 200 成功，**依赖重试**）
- 3.3.0：同名方法改成真正的连接超时（`10.255.255.1:8080` 不可达），原场景改名 `readTimeoutFails` 并补 `assertFailure(SocketTimeoutException.class)`

修复同时改了**被测代码**和**断言**，是 M3「原断言是否仍适用」的现成样本。

## 意图与声明（Q3 判据的直接材料）

| 材料 | 说了什么 | 没说什么 |
|---|---|---|
| `3b44fa37` commit message | "Attempt an alternate route when a connect times out"，声明为修 #1736 的有意变更 | 未提删除了「读超时不重试」和「非复用连接不重试」两条守卫 |
| 3.2.0 CHANGELOG | 5 条修复，无一条涉及重试范围 | 完全未记录这次行为变化 |
| `51e4e3984` commit message | 明确写出「连接阶段超时可恢复，发送后读超时不可恢复」 | 未提 `streamCount == 1` 守卫未恢复 |
| 3.3.0 CHANGELOG | 一句 "Fix: Improve recovery from failed routes." | 未说明这是 POST 重发的行为变更 |

结论：**commit message 与 issue 能反映意图，CHANGELOG 不能**。做意图判据时不能只读 CHANGELOG。

## 本地 git 仓库

`okhttp-git/` 是部分克隆（partial clone）：

```bash
git clone --filter=tree:0 --no-checkout https://github.com/square/okhttp.git okhttp-git
```

- 下拉内容只有 commit 对象，**2 分 36 秒 / 2.9MB / 7439 个对象**，含 144 个 tag 与 `main`。若改用默认（连 tree 一起拿）按本机 20KB/s 要 20 分钟以上，`--depth=1` 单 tag 也要 32 秒/756KB，所以用 `tree:0` 是唯一可行解。
- 可用：`git log`、`git log -1 <sha>`、`git branch -a`、`git tag`、`git rev-list`、`git show <sha> --stat`（首次会按需拉该提交的 tree，实测 7.7 秒）。
- 代价：**任何需要文件内容的操作都会触发按需下载**（`git checkout`、`git show <sha>:<path>`、`git diff`、`git log -S`、`git blame`），每次几十 KB 到几 MB，按 20KB/s 折算约 10–60 秒起步。要某个版本的完整树，直接下 codeload 快照（3.4MB，直连几秒）比 `git checkout` 更快。
- 工作区是空的（`--no-checkout`），别指望在这里直接读源码；读源码用旁边的 `okhttp-parent-*` 快照。

## 未能拿到的部分

- **CI 记录**：这段历史在 Travis CI（`travis-ci.org` 已于 2021 年停止服务），GitHub Actions 到 2019 年才引入，2016 年的构建日志不存在公开副本。替代证据是版本发布日期 + issue 时间线。

## 实验注意点

1. **别用 tag 对 tag 的 diff 当变更集**。3.2.0→3.3.0 之间还有 `refusedStreamCount` 引入、`RealConnection` 健康检查改写、`Response` 时间戳提升等重构，噪声远大于本次修复。要干净输入就用 `okhttp-BEFORE-c9ad163` → `okhttp-AFTER-51e4e398`。
2. **3.3.0 ≠ 修复提交**。3.3.0 在修复之后又重构过，语义等价、结构不同，行级对应时会被误判成新增差异。
3. **`streamCount == 1` 守卫至今缺失**，可作为一个「差异存在但不构成回归」的对照样本，用来检验 Q3 是否会误报。
4. 3b44fa3 是**为了修另一个 bug（#1736）而引入**的这个回归。说明"变更意图正当"与"产生回归"可以同时成立。

## 来源 URL

- 源码包：`https://github.com/square/okhttp/archive/refs/tags/parent-{2.7.5,3.0.0-RC1,3.2.0,3.3.0}.tar.gz`
- 提交快照：`https://codeload.github.com/square/okhttp/tar.gz/{51e4e39842596ece3d0d2c327911a7702607cb3e,c9ad163}`
- diff：`https://github.com/square/okhttp/commit/{51e4e398…,3b44fa37…,d8213e81…}.patch`
- issue：`https://github.com/square/okhttp/issues/{2394,1736,2443,2473}`；API 原始数据见 `gh-api/`
- gist：`https://gist.github.com/ktchernov/2a1b6ad8a0b0f12634a55b9e2551395e`、`https://gist.github.com/ktchernov/5785e6d6664a9f306c01632b95492fdd`
