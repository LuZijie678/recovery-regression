# 关卡 1 结果分类（run 20261127-191222）

## 执行矩阵

| 案例 | 版本 | 正常条件 | 故障条件 | 断言理由（故障） |
|---|---|---|---|---|
| C1 | 2.7.5 | PASS | PASS | read_timeout_surfaced_no_resend |
| C1 | 3.2.0 | PASS | FAIL | request_resent_after_read_timeout |
| C1 | 3.3.0 | PASS | PASS | read_timeout_surfaced_no_resend |
| C2 | 2.7.5 | PASS | PASS | alternate_route_used_and_succeeded |
| C2 | 3.2.0 | PASS | PASS | alternate_route_used_and_succeeded |
| C2 | 3.3.0 | PASS | PASS | alternate_route_used_and_succeeded |
| C3 | 2.7.5 | PASS | PASS | 408_returned_to_caller |
| C3 | 3.2.0 | PASS | FAIL | post_resent_after_408 |
| C3 | 3.3.0 | PASS | FAIL | post_resent_after_408 |

## 按 §8.2 判定

| 案例 | 旧版 | 新版 | 旧 | 新 | 结论 | 新版服务端重复 POST |
|---|---|---|---|---|---|---|
| C1 | 2.7.5 | 3.2.0 | PASS | FAIL | confirmed_regression | L1×2（同体=True） |
| C1 | 3.2.0 | 3.3.0 | FAIL | PASS | possible_fix | 无 |
| C1 | 2.7.5 | 3.3.0 | PASS | PASS | no_regression_observed | 无 |
| C2 | 2.7.5 | 3.2.0 | PASS | PASS | no_regression_observed | 无 |
| C2 | 3.2.0 | 3.3.0 | PASS | PASS | no_regression_observed | 无 |
| C2 | 2.7.5 | 3.3.0 | PASS | PASS | no_regression_observed | 无 |
| C3 | 2.7.5 | 3.2.0 | PASS | FAIL | confirmed_regression | L1×2（同体=True） |
| C3 | 3.2.0 | 3.3.0 | FAIL | FAIL | both_fail_compare_reasons | L1×2（同体=True） |
| C3 | 2.7.5 | 3.3.0 | PASS | FAIL | confirmed_regression | L1×2（同体=True） |

结论名对照：confirmed_regression = 当前适用检查下的新增回归；no_regression_observed = 当前测试未发现回归；both_fail_compare_reasons = 旧版也失败；possible_fix = 可能修了旧问题；invalid_execution = 执行/注入无效，不计作业务结论。

注意：这里只做到「断言判据」，尚未评估断言适用性与变更意图，因此 confirmed_regression 仍是候选，不是最终定性。
