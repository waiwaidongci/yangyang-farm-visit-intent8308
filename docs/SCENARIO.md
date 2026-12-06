# 社区农场体验项目检索意图操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `stage-catalog` | revision, created |
| 2 | `stage-policy` | revision |
| 3 | `publish-catalog` | generation |
| 4 | `publish-policy` | generation |
| 5 | `stage-catalog` | revision, created |
| 6 | `publish-policy` | HTTP 409 |
| 7 | `recommend-farm-sessions` | reason, count |
| 8 | `explain-visit-intent` | tokens, intent |
| 9 | `recommend-farm-sessions` | count, reason |
| 10 | `record-signal` | HTTP 409 |
| 11 | `record-signal` | inserted |
| 12 | `recommend-farm-sessions` | count, reason |
| 13 | `read-rest-schedule` | sessions |
