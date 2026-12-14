# M1 最小 change_set 联调样例

[change_set.json](change_set.json) 是依据[接口契约草案](../../../../docs/m1/M1-CONTRACT.md)手写的 UTF-8 样例。源码位置分别相对于 [old/](old/) 和 [new/](new/)。两份 Java 源码用来人工复核方法描述符和行号。

| 记录 | B 侧应读到的含义 |
|---|---|
| `c1` | 新增 `adjust(int)` 的条件语句，只有新版位置。 |
| `c2` | 删除 `adjust(String)` 的条件语句，只有旧版位置。两条 `adjust` 通过 JVM 方法描述符区分。 |
| `c3` | `adjust(int)` 的局部变量初始化有修改，两侧行号分别为 5 和 6。 |
| `c4` | 旧版的条件返回被拆成多条语句，无法选择唯一新版位置。保留 `UPDATE` 和对应诊断。 |
| `statement_mappings[0]` | 同一条未修改的返回语句从旧版第 6 行移到新版第 7 行。 |

样例用于检查解析、位置关联和诊断处理。两侧均有 `VERSION_PROVENANCE_UNAVAILABLE`，因为样例只提供手写源码。历史提交的自动提取和匹配由 A 的后续实现交付。
