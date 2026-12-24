# M2 A4 路径配对与去重

**结论**　两组 OkHttp 历史样本的 84,913 条目标逐条对照通过。保留原路径 ID 和目标 ID 后，132 对已对齐路径只需构建 33 次联合求解任务，另外 99 次复用已有结果。8 条 SAT、124 条 UNSAT 和 84,781 条未对齐记录均保留。每组各回放 1 条代表目标，实测方向与预测一致，另外 6 条 SAT 未执行。

[分工清单](../../m2/M2-NEXT-STEPS.md) · [契约](../../m2/M2-CONTRACT.md) · [对照数据与回放事件](a4-pairing.json) · [14 项专项回归](../../../work/m2/tests/test_a4_pairing.py)

## 1　哪些路径对无法联合注入

M2 需要给新旧版本施加同一物理故障。两侧的逻辑请求、尝试序号和物理边界必须同时匹配。假如一侧只在连接时可注入，另一侧只在读取响应体时可注入，就无法做这一对照。此时保留两侧路径编号，记为 `NO_CORRESPONDENCE / NOT_SOLVED`。

| 未对齐原因 | 引入组 | 修复组 | 合计 |
|---|---:|---:|---:|
| 两侧都没有 hook | 29,790 | 44,376 | 74,166 |
| 仅旧侧缺 hook | 2,898 | 2,995 | 5,893 |
| 仅新侧缺 hook | 982 | 3,740 | 4,722 |
| 坐标无效、超界或请求与序号不匹配 | 0 | 0 | 0 |
| 缺少可用边界 | 0 | 0 | 0 |
| 双方都有边界但没有交集 | 0 | 0 | 0 |
| **合计** | **33,670** | **51,111** | **84,781** |

本批历史样本的未对齐全部来自至少一侧没有 hook。要扩大可比较范围，优先核对缺失的请求和响应状态、路径可行性及实际注入证据。单纯放宽物理边界无法消除这些缺口。

### 从一条目标回查原因

在引入组的 `verified_goals.json` 按目标 ID 查 `no_correspondence_reason`，再用两侧路径 ID 回查同组 `path_summaries.generated.json` 中的 `injection_hooks`。目标 ID 属于各自的版本对。

| 目标 | 旧路径 | 新路径 | 核对结果 |
|---|---|---|---|
| G0001 | old-480-1 | new-486-1 | 两侧均为 Call.getResponse，新侧有发送动作，两侧都缺少注入点 |
| G0329 | old-480-1 | new-5625-1 | 只有新侧 HttpEngine.recover 提供 L1/1 读响应故障坐标 |
| G19758 | old-5640-1 | new-480-1 | 只有旧侧 HttpEngine.recover 提供该坐标 |
| G20102 | old-5640-2 | new-5625-6 | 两侧均能在 L1/1 读完请求体后扣留响应，实机命中 |

历史组没有边界冲突，因此单独用[受控样例](../../../work/m2/fixtures/path_summaries_min.json)验证。`old_connect_only` 支持 `during_connect`，`new_body_only` 支持 `during_response_body`。二者都属于 L1/1，结果为 `BOUNDARY_MISMATCH`，未生成故障计划。受控样例不计入上表。

## 2　哪些计算可以复用

[联合求解器](../../../work/m2/solver/joint_solver.py)按变更 ID 和锚点 ID 建索引。多个变更同时命中同一锚点对时只处理一次，仍按新侧原始顺序输出。每个锚点保留原有路径预算。单侧未匹配、受限切片降级以及单侧已证不可行的处理规则保持不变。

1. **比较动作**　对方向相同、两侧有序动作列表分别相同的组合复用差异判定。动作相同的候选不会生成联合目标。
2. **检查注入点**　按两侧完整 hook 列表复用[对齐检查](../../../work/m2/solver/fault_model.py)。多 hook 时保留所有可匹配的边界与故障符号组合。未匹配的每对路径各自输出原因和诊断。
3. **联合求解**　只有两侧路径除 `path_id` 外内容分别完全相同，且没有新增诊断、结果确定为 SAT 或 UNSAT 时，才复用求解结果。路径条件、符号来源、可行性或节点序列改变都会重新求解。每次求解入口调用独立缓存，不跨快照、模型或预算复用。
4. **保留证据**　对每一原始路径对分别生成目标，保留各自的编号、截断信息和计划。回放只回填实际执行的目标。重复结果仍可按原 ID 检索，输出文件大小不会随计算次数同比减少。

| 工作量 | 引入组，优化前 → 后 | 修复组，优化前 → 后 | 两组合计，优化前 → 后 |
|---|---:|---:|---:|
| 动作比较次数 | 44,076 → 152 | 58,157 → 244 | 102,233 → 396 |
| 注入点对齐检查次数 | 33,710 → 4 | 51,203 → 4 | 84,913 → 8 |
| 联合求解任务构建次数 | 40 → 10 | 92 → 23 | 132 → 33 |
| 保留的原始目标数 | 33,710 → 33,710 | 51,203 → 51,203 | 84,913 → 84,913 |

两组的 102,233 对候选中有 17,320 对动作相同。余下 84,913 对里，84,781 对无法对齐，132 对可以联合求解。单项任务可能尝试多种物理故障，表中仅统计任务构建次数，未统计 Z3 内部检查次数。计数可在结果顶层 `pairing` 和 `summary.no_correspondence_by_reason` 查看。

本机计时只包括对已加载数据执行 `solve_path_summaries`，每版预热一轮后测三轮，按两组耗时之和取中位数。基线 2.150 秒，A4 为 0.998 秒，约减少 54%。不含 M1、采集、路径提取、JSON 读写和回放。耗时会受机器负载影响，验收以计数、目标一致性和实测结果为准。

## 3　有效计划是否丢失

| OkHttp 版本对 | SAT | UNSAT | 代表目标 | 实测 L1 请求次数，优化前 / 后 |
|---|---:|---:|---|---|
| 引入 `3b44fa37^ → 3b44fa37` | 4 | 36 | G20102 | 1 → 2 / 1 → 2 |
| 修复 `51e4e398^ → 51e4e398` | 4 | 88 | G35292 | 2 → 1 / 2 → 1 |

两组分别按共享输入、前置操作、故障坐标、计划与预测差异去重，均只有一个有效计划。实机在 L1 第一次请求体读完后扣留响应 1,000 ms，两侧均激活。两组使用同一物理操作，预测方向相反。联合 UNKNOWN、TIMEOUT、降级枚举均为 0。单侧符号执行的 UNKNOWN 属于 B 侧统计，不在此处相加。

[对照脚本](../../../work/m2/tests/verify_a4.py)检查版本、模型、M1 图、快照、路径摘要及预算，逐条比较目标顺序和所有原求解字段，单独核对回放。归档中的 `common_goals_sha256` 对去掉回放及 A4 新增原因字段后的目标列表求摘要，`examples` 列出未对齐样例，`sat_paths` 和 `plans` 给出 8 组路径编号、计划键及两组回放证据。

## 4　复验方法

基线为 [0e5dd98](https://github.com/LuZijie678/recovery-regression/commit/0e5dd985f16f3f6191fb82849b55053d4d663689)。本地使用 JDK 17.0.21.1、Python 3.15.0、Z3 5.5.0。M1 53/53、M2 125/125 通过，无跳过。沿用 [B8](b-phase2.md) 的同批输入，关闭降级枚举。每锚点最多 8 条路径、发送上限 3、调用深度 4、单次 SMT 超时 2 秒。

如已按 [B 侧指南](../../../work/m2/B-GUIDE.md#phase2) 构建 Harness 和两组历史 JAR，可在仓库根目录运行下列 PowerShell 命令。首次准备基线使用独立目录，不切换当前分支。依赖目录通过 `RECOVERY_ASSETS` 共用。

```powershell
python -m unittest discover -s work/m2/tests -p 'test_a4_pairing.py' -v
if (-not $env:RECOVERY_ASSETS) { $env:RECOVERY_ASSETS = (Resolve-Path .assets).Path }
$base = (Resolve-Path work/m1/out/b-history).Path
$dir = "work/m2/out/a4"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
git archive --format=zip --output="$dir/base.zip" 0e5dd98
python -m zipfile -e "$dir/base.zip" "$dir/base"
python "$dir/base/work/harness/python/build.py"
python "$dir/base/work/m2/tests/verify_b_phase2.py" --base $base --out "$dir/before"
python work/m2/tests/verify_b_phase2.py --base $base --snapshots "$dir/before" --out "$dir/after"
python work/m2/tests/verify_a4.py --before "$dir/before" --after "$dir/after" --out "$dir/comparison.json"
```

新采集的快照哈希可能与归档不同，前后两次必须使用同一份快照。A4 的本地对照不替代 A5 采样、AB2 跨库验证和第三阶段联合验收。
