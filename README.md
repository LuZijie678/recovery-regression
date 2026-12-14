# HTTP 客户端依赖升级回归检测

本仓是课题的本地 Git 主仓。研究目标是用代码变更定位受影响的故障恢复行为，再通过差分测试判断是否引入业务回归。截至 2026-12-12，三案例回放与阶段对齐已有首轮验收证据；M1 纯静态变更影响分析已完成 A+B 联合验收、双签复核（53/53 自动化测试通过：A 19 项 + B 29 项 + B 扩展 5 项）、第 1–6 项增强（`guard_details` 导出、`CODE` 种子定位补齐、`LambdaMetafactory` 跨 Lambda 建边、同 JAR 按需扩展 `owners`、匿名类/局部类 JVM 二进制名解析与无 hook 通用阶段识别），以及 OkHttp 历史归档与 42 个跨库 Java 版本对全量重跑刷新（建图 42/42、可执行语句 99.52%、具体方法可执行 `CODE` 种子 99.90%、235,886 锚点孤立 `CALL_OUTCOME = 0`）。当前里程碑转向 M2（有界 Java 路径条件求解及与 M1、运行回放的衔接）。

- [文档总索引](docs/README.md)
- [进度与证据](docs/STATUS.md)
- [M1 两人分工、交付和验收](docs/m1/M1-PLAN.md) / [M1 接口契约](docs/m1/M1-CONTRACT.md) / [M1 后续可完善项](docs/m1/M1-IMPROVEMENTS.md)
- [M2 两人分工、交付和验收](docs/m2/M2-PLAN.md) / [M2 接口契约草案](docs/m2/M2-CONTRACT.md)
- [算法设计 v4](docs/ALGORITHM-IMPLEMENTATION-v4.md)
- [课题定义与研究记录](docs/RESEARCH.md)

## 仓库结构

| 路径 | 内容 |
|---|---|
| [work/m1/](work/m1/) | M1 静态变更影响分析（A 源码差异与映射、B 字节码图与切片、测试与跨库盲测脚本） |
| [work/harness/](work/harness/) | 本地固定服务端、运行记录与阶段对齐 |
| [docs/evidence/](docs/evidence/) | 已归档的验收记录与实验材料索引 |
| [tools/](tools/) | 运行入口和 JAR 的 SHA-256 清单 |

脚本默认从仓库内的 `.assets/` 读取 JDK、依赖 JAR 和第三方源码快照。Git 忽略此目录，其他机器克隆后需准备同样的目录结构，或用 `RECOVERY_ASSETS` 指向已有资产。若环境设置了 `JAVA_HOME`，它会覆盖资产中的 JDK，运行基线时请使用 JDK 17。完整 JAR 路径和校验值见 [依赖清单](tools/dependency-lock.csv)，源码来源见 [上游材料索引](docs/evidence/upstream-index.md)。

```text
.assets/
  tools/jdk17/          # 可用 JAVA_HOME 覆盖
  work/m1/tools/lib/    # GumTree、Soot 及依赖
  work/jars/            # OkHttp 2.7.5 / 3.2.0、Okio
  work/harness/lib/     # OkHttp 3.3.0、ASM
  work/upstream/        # 历史源码快照，供静态分析示例使用
```

## 在 Windows 上运行已有基线

从仓库根目录启动 PowerShell 7，使用 JDK 17。第一个命令校验整套回放和分析依赖。

```powershell
./tools/verify-assets.ps1
./tools/m1.ps1 -Action Build

$assets = if ($env:RECOVERY_ASSETS) { $env:RECOVERY_ASSETS } else { '.assets' }
$source = 'okhttp/src/main/java/okhttp3/internal/http/StreamAllocation.java'
./tools/m1.ps1 -Action GumTree `
  -OldSource "$assets/work/upstream/okhttp-BEFORE-c9ad163/$source" `
  -NewSource "$assets/work/upstream/okhttp-AFTER-51e4e398/$source"
./tools/m1.ps1 -Action Soot `
  -TargetClassPath @("$assets/work/jars/okhttp-3.2.0.jar", "$assets/work/jars/okio-1.7.0.jar") `
  -ClassName okhttp3.internal.http.StreamAllocation -Method isRecoverable
```

两个分析原型的 UTF-8 报告写入 `work/m1/out/reports/`。运行完整 M1 自动化测试与归档核验：

```powershell
python -m unittest discover -s work/m1 -p 'test_*.py' -v
python work/m1/verify_b_evidence.py --statement-evidence docs/evidence/m1/statement-evidence.json
```

完整 M1 联调与跨库盲测入口见 [M1 说明](work/m1/README.md) 与 [B 模块代码导读](work/m1/B-GUIDE.md)。回放使用 Python 3.10+ 运行 `python work/harness/python/run_all.py`，输出写入 `work/harness/runs/`。
