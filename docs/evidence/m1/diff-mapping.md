# M1 A 历史样本验收

两组提交及其源码树均已从 OkHttp 上游下载到 `.assets/work/upstream/okhttp-git`。本地分支 `m1-introduce`、`m1-fix` 指向两个目标提交，`git rev-parse <分支>^` 已核对父提交。`git fsck --connectivity-only` 通过。原始补丁和之前的源码快照也保存在 `.assets/work/upstream/`。

| 样本 | 旧提交 | 新提交 | 本地输出目录 |
|---|---|---|---|
| 引入 | `00c9db7859ed4edac380b25c3be61afd9ece0e5d` | `3b44fa37675c1d68298283ae4b8b45cd5771888d` | `work/m1/out/okhttp-introduce/` |
| 修复 | `c9ad163e92fe252f23b743d694f68967a29eae7c` | `51e4e39842596ece3d0d2c327911a7702607cb3e` | `work/m1/out/okhttp-fix/` |

### 构建和复跑

从仓库根目录复跑。构建使用 POM 指定的 Okio 1.6.0 与 JDK 17，按 `--release 8 -g` 生成静态分析所需的字节码。JAR 包含 `okhttp`、`okhttp-urlconnection` 和 `okhttp-ws` 的主代码，测试文件在源码层复查。每组目录包含 `old.jar`、`new.jar`、两份构建清单和 `change_set.json`。

另一工作区可在空的上游目录执行 `git init`，再运行下列命令获取相同输入及本地引用。

```powershell
git -C .assets/work/upstream/okhttp-git fetch --no-tags --depth=2 https://github.com/square/okhttp.git `
  3b44fa37675c1d68298283ae4b8b45cd5771888d:refs/heads/m1-introduce `
  51e4e39842596ece3d0d2c327911a7702607cb3e:refs/heads/m1-fix
```

```powershell
$history = '.assets/work/upstream/okhttp-git'
$ref = 'm1-fix' # 引入组用 m1-introduce
$out = 'work/m1/out/okhttp-fix' # 引入组用 work/m1/out/okhttp-introduce
$old = "$ref^"
$new = $ref
$okio = '.assets/work/jars/okio-1.6.0.jar'
$jdk = '.assets/tools/jdk17'
./tools/m1.ps1 -Action Build
python work/m1/build_okhttp_snapshot.py --repo $history --ref $old --okio $okio --jdk $jdk --output "$out/old.jar"
python work/m1/build_okhttp_snapshot.py --repo $history --ref $new --okio $okio --jdk $jdk --output "$out/new.jar"
python work/m1/change_set.py --repo $history --old $old --new $new `
  --old-classpath $okio --new-classpath $okio `
  --old-jar "$out/old.jar" --old-manifest "$out/old.manifest.json" `
  --new-jar "$out/new.jar" --new-manifest "$out/new.manifest.json" `
  --output "$out/change_set.json"
```

四个工件的实际哈希与生成清单和 `change_set.json` 中记录的值一致。

| 工件 | SHA-256 |
|---|---|
| 引入组 `old.jar` | `6488bec7bb780b415bae9093d6f74ca693d343912a8ba5af8b45ee5a501e4a9a` |
| 引入组 `new.jar` | `0803e171f738d923409b25cd45be3948d25af4cb5e29da654051024710764343` |
| 修复组 `old.jar` | `ac83d8057edfec80756c9721191691e1ded14f7256b9f446489a78b8ad35bd2e` |
| 修复组 `new.jar` | `b08c83910d053e5bc7f3bf02f34b1ea92a704a032260766de283a53422d7393b` |

### 修复提交对

| 文件 | 复核位置与结果 |
|---|---|
| `CallTest.java` | 新增 `SocketTimeoutException` 导入，修改 `connectTimeoutsAttemptsAlternateRoute`，新增 `readTimeoutFails` 和异常断言。旧测试体与新 `readTimeoutFails` 有多条相同语句，报告 `MOVE_MAPPING_UNRESOLVED`。 |
| `HttpURLConnectionImpl.java` | `execute(Z)Z` 在第 493、506 行两条恢复调用分别增加 `true`、`false`。 |
| `RealCall.java` | `getResponse` 在第 248、258 行两条恢复调用分别增加 `true`、`false`。 |
| `HttpEngine.java` | `sendRequest` 的 Javadoc 变化为 `COMMENT`。`recover` 的两组描述符各加入一个 `Z`，调用处传递 `routeException`。 |
| `StreamAllocation.java` | `recover` 与 `isRecoverable` 的描述符增加 `Z`。第 336 行把 `SocketTimeoutException` 条件与 `routeException` 合取，旧、新返回语句被对应。 |

12 月 5 日复验的 30 条变更均至少有一侧落在原始补丁的增删行，四处新增形参只记录新侧位置。用 `javap -p -s -l` 对两侧 `StreamAllocation` 核对了 `isRecoverable` 的 JVM 描述符和第 336 行。两侧提交号均来自 Git 对象。

### 引入提交对

报告的 12 个文件与 `git diff --name-only` 一致。12 月 5 日复验排除了 10 条相同导入的重排，保留的 169 条变更均至少有一侧落在原始补丁的增删行。Git 模式直接使用提交差异的增删行约束 AST 动作和注释记录。

| 文件 | 复核位置与结果 |
|---|---|
| `StreamAllocation.java` | 旧第 324 行 `streamCount == 1` 守卫和旧第 355 行 `isRecoverable(RouteException)` 均为删除。旧第 348–349 行的超时分支对应新第 325–326 行，旧 `return false` 改为 `SocketTimeoutException` 判断。SSL 分支的跨守卫候选已从对应和变更记录中排除。 |
| `HttpEngine.java` | 删除旧第 343–363 行的 `recover(RouteException)`，第 448 → 426 行改用 `connectionFailed(null)`。 |
| `Call.java` | 第 294 行改为将 `e.getLastConnectException()` 交给恢复入口。 |
| `HttpURLConnectionImpl.java` | 第 472 行从传入 `RouteException` 改为传入连接异常。 |
| `WebSocketCall.java` | 第 185 行调用 `streamFinished` 时新增 `true` 参数。 |
| `Http1xStream.java` | `endOfInput` 及其调用方调整，旧第 355 行开始改动读取完成和意外结束的处理。 |
| `Http2xStream.java` | 第 292 行调用 `streamFinished` 时新增 `false` 参数。 |
| `RealConnection.java` | 第 77 行计数器由 `streamCount` 改为 `successCount`。 |
| `CallTest.java` | 新第 783 行引入 `connectTimeoutsAttemptsAlternateRoute`，新第 2173 行为失败测试配置关闭重试的客户端。 |
| `URLConnectionTest.java` | 第 2347、2351 行附近的 `MockResponse` 链式调用只改了换行。 |
| `RecordingProxySelector.java` | 第 31–33 行调整三个字段的顺序和访问修饰符。 |
| `RouteSelectorTest.java` | 新第 151–161 行以匿名 `ProxySelector` 模拟返回 `null` 的分支。 |

用 `javap` 确认旧、新 JAR 中 `recover` 的重载差异。两组所有改动的主代码文件均有对应类进入两侧 JAR，报告中有完整主代码位置的类、方法名和 JVM 描述符已与同侧 JAR 核对。2026-12-08 固定 `declaration_targets` 有序序列化、补齐变更侧多行调用提示并新增无独立字节码指令结构头标注（`STRUCTURAL_ONLY`）后，15 项集成测试全部通过，包括相同返回语句出现在不同守卫内、`change_set.json` 字节级确定性及结构头边界的回归用例。报告保留文件级、类级、测试源码以及无法唯一匹配的诊断，供联合分析判断范围。A 方对 2026-12-08 归档的联合审核记录见 [交叉审核记录](dependence-slicing.md#交叉审核记录)。
