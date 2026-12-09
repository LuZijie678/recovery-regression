# M1 三层统计 B 侧补充审核

2026-12-09，Codex 受 B 侧负责人委托，在本机 D 盘指定仓库内完成独立技术复核。**通过**，适用于 `cf2e4ce6e69cb63a6744668b9204dd75286f0d14` 的两组归档与三层生产语句对统计。12 月 8 日的签字继续对应 `a63f4c3`。[原审核材料](../b-review-20261208/README.md)

| 样本 | 全量 AST，双侧定位 / 总数 | 可执行语句 | Jimple 可直连语句 | 未解释漏配 |
|---|---:|---:|---:|---:|
| 引入 | 1141/1189 | 1141/1146 | 1141/1141 | 0 |
| 修复 | 748/785 | 748/751 | 748/748 | 0 |

- 在仓库内的精确提交快照中重新编译 M1，用 unittest discovery 重跑完整 A+B 测试，32/32 通过。快照中的跟踪文件逐个核对了 Git blob ID。[完整测试日志](tests.log)
- 用本地 OkHttp Git 历史和归档的 statement-evidence.json 运行验证器，重算的 JSON 与 history-statistics.json 逐字段相同。两个静态报告均为 PARTIAL。[验证日志](verify-tiers.log)
- 用独立脚本按映射编号核对全部生产语句缺口，引入组扣除 43 对结构语句、3 对布尔折叠、2 对 continue；修复组分别为 34、1、2。对后两类共 8 对逐侧重新执行 javap 并复算证据，与档内明细一致。continue 的证据是源码循环及字节码回边上下文，未取得每条 continue 与单条跳转的唯一对应。第三层 100% 的分母限于可直连语句。[独立计数与工件摘要](tiers-independent.log)
- 补充反汇编使用同提交、同源码树的本地独立构建 JAR。四个文件的 SHA-256 均与各自清单相符，与原归档批次的 JAR 哈希不同。本次没有重新生成整套历史分析报告。

从仓库根目录复验，最后一条的两个目录参数分别指向本地上游 Git 仓和含 introduce、fix 两组 JAR 及清单的目录。

```powershell
./tools/m1.ps1 -Action Build
python -m unittest discover -s work/m1 -p 'test_*.py' -v
python work/m1/verify_b_evidence.py --history .assets/work/upstream/okhttp-verified --statement-evidence docs/evidence/m1/statement-evidence.json
python docs/evidence/m1/b-review-20261209/recheck_tiers.py . .assets/work/upstream/okhttp-verified work/m1/out/local-20261206-171325
```
