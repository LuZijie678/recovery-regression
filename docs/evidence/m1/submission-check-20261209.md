# M1 GitHub 提交核对记录

核对日期为 2026-12-09（北京时间）。核对对象为 LuZijie678/recovery-regression 的远端提交、文件内容、分支和 PR。查询时仅列出 `main`，PR 列表为空。主分支最新提交为 `cf2e4ce6e69cb63a6744668b9204dd75286f0d14`，提交时间为 12 月 9 日 10:48:52。[主分支快照](https://github.com/LuZijie678/recovery-regression/tree/cf2e4ce6e69cb63a6744668b9204dd75286f0d14)

| 时间（北京时间） | 已进入 main 的内容 | 核对结果 |
|---|---|---|
| 12-08 22:47:41 | [验证器修正](https://github.com/LuZijie678/recovery-regression/commit/0e249e2257b045fc5228a59bcdd3f74230afb560) | 提交时的文件 blob 与本地交付包一致。最新文件仍检查前向证据是否提前使用深度截断摘要。 |
| 12-08 22:48:25 | [两项 B 侧测试](https://github.com/LuZijie678/recovery-regression/commit/d616737cb742bbda203ee7a2862b714693e5977f) | 提交时的测试文件 blob 与本地交付包一致。当前文件仍保留提前截断反例、跨行调用作为变更种子两项测试。 |
| 12-08 22:51:17 | [B 侧签字](https://github.com/LuZijie678/recovery-regression/commit/9ce288cbe90376b33c5ea0a3071f1756c0ebc6d9) | 交叉审核表中已填写 B 行，正文明确限定为 `a63f4c3`。记录含 1,458 个锚点、6,441 条关联和该次复核的 8 项测试。 |
| 12-09 10:48:52 | [三层语句统计与字节码核查](https://github.com/LuZijie678/recovery-regression/commit/cf2e4ce6e69cb63a6744668b9204dd75286f0d14) | 在已有 B 修正上更新了验证器、测试、证据和契约。重新上传旧 ZIP 整文件会覆盖后续修改。 |

## 签字与证据

当前状态页记录 32 项自动化测试通过，两份静态报告均为 `PARTIAL`。引入组 / 修复组的全量 AST 语句覆盖率为 96.0% / 95.3%，可执行语句为 99.6% / 99.6%，Jimple 可直连语句为 100.0% / 100.0%。状态页写明双方签字对应 `a63f4c3`，后续统计已补充验证。此次只核对提交与文档，没有重跑测试，也未发现 B 对新版统计另行签字的记录。[状态页](https://github.com/LuZijie678/recovery-regression/blob/cf2e4ce6e69cb63a6744668b9204dd75286f0d14/docs/STATUS.md) · [交叉审核表](https://github.com/LuZijie678/recovery-regression/blob/cf2e4ce6e69cb63a6744668b9204dd75286f0d14/docs/evidence/m1/dependence-slicing.md#交叉审核记录)

当前提交树中已有两份历史分析归档和仓库复现日志。此前 B 侧单独交付的 `docs/evidence/m1/b-review-20261208/` 目录尚未入库，其中包含 `README.md`、`review.log` 和 `verify_depth_one.py`。若要保存该次独立审核的完整证据，可按原基线归档这三份文件。核对记录保存在本地，本次没有修改远端仓库。

## 核对后的更新

上述内容保留本次提交核对时的状态。随后 B 在本机重跑了 `cf2e4ce` 的 32 项测试并完成三层统计补充审核。[新版签字与日志](b-review-20261209/README.md) · [12 月 8 日按原基线归档的材料](b-review-20261208/README.md)
