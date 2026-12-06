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

# 游园路线演示

在新数据库中运行 `python3 -m service --db state/tour.sqlite3 demo --scenario fixtures/tour.json`。
故事线：一家人想看山羊互动和剪羊毛，计划串场并赶上接车；羊舍检票后小桥封闭，
从羊舍散场接着排；绕池塘能多看鸭子，走近路步行减半，两条路都赶得上车。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `stage-catalog` | revision, created |
| 2 | `stage-policy` | revision |
| 3 | `publish-catalog` | generation |
| 4 | `publish-policy` | generation |
| 5 | `record-signal` | inserted |
| 6 | `record-signal` | inserted |
| 7 | `plan-tour-route` | created, version, next, pickup |
| 8 | `check-tour-stop` | advanced, next |
| 9 | `check-tour-stop` | advanced=false（重试不重复推进） |
| 10 | `check-tour-stop` | advanced, next=null |
| 11 | `close-tour-link` | recorded, closed_links |
| 12 | `read-tour` | stale=true（旧路线经过封闭小桥） |
| 13 | `record-signal` | inserted |
| 14 | `reroute-tour` | version=2, next=duck-feed, rationale |
| 15 | `check-tour-stop` | HTTP 409（旧版本检票被拒） |
| 16 | `check-tour-stop` | advanced=false（已检场次照留） |
| 17 | `check-tour-stop` | advanced, next=null |
| 18 | `read-tour` | state=complete |
