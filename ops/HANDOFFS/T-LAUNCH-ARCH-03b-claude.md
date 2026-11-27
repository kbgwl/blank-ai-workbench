# T-LAUNCH-ARCH-03b 开发交接单（同步 `/run` 退役开关）

## 任务与范围

`ARCH-03` 的第二步：为同步 `POST /tasks/{id}/run` 提供按部署退役的能力，
同时保持异步入口 `POST /tasks/{id}/start` + `GET /tasks/{id}/run` 可用。

- 已实现：
  - `api/routes/tasks.py` 新增 `run_endpoint_retired()`，读
    `BLANK_RUN_ENDPOINT_RETIRED`（1/true/yes/on）。
  - `run_task()` 统一返回 `Deprecation: true` 响应头；开关打开时在读取任务
    之前返回 **410** + `run_endpoint_retired`，不会创建 `AgentRun` 或事件。
  - 默认关闭：老客户端、evals 与现有测试行为不变。
- 明确未实现：
  - 没有直接删除路由（删除会破坏现有脚本与约百个同步测试；退役开关先把
    迁移路径准备好）。
  - 前端/CLI/evals 迁移到 `/start` + 轮询未做。

## 修改内容

- `services/api/src/blank_api/api/routes/tasks.py`：退役开关与 Deprecation 头。
- 新增 `services/api/tests/test_run_retire_v498.py`：开关解析 + 410 + `/start` 可用。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `test_run_retire_v498 + test_agent_v04 + test_backend_autostart_v101` | **24 passed** | 410、Deprecation、异步入口 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 10:17，`logs/pytest-arch03b-a-2026-11-27.log` |
| 分段全量 M–Z | **3165 passed / 24 skipped** | 11:16，`logs/pytest-arch03b-b-2026-11-27.log` |
| 合计 | **5168 passed / 24 skipped / 3 deselected** | 含新增 2 条退役判据 |

## 风险与需要审查的点

- **默认行为不变**：只有显式设置环境变量才 410；不会影响现有部署。
- **错误码**：新错误码 `run_endpoint_retired`，前端若统一处理错误需识别。
- **迁移文档**：建议在 README/CHANGELOG 写明 `/start` + 轮询的用法。
- **全量为分段执行**：两段文件集互补，合计覆盖全部测试文件。

## 建议人工验收

1. 不设开关，调用 `/run`，确认响应头带 `Deprecation: true` 且行为不变。
2. 设 `BLANK_RUN_ENDPOINT_RETIRED=1`，确认 `/run` 410 且没有新建 run，
   `/start` 仍 202。
3. 全量通过后，再迁移 evals/scripts 并评估删除路由。
