# T-LAUNCH-ARCH-02r 开发交接单（模型重试/续写辅助外移）

## 任务与范围

`AgentSession` 拆分的第二刀：把模型调用的重试、退路与续写判定移出 graph.py。

- 已实现：
  - 新增 `services/agent/model_helpers.py`，容纳 429 重试、transient 重试、
    整包退路、输出预算恢复、continuation/thinking nudge 的常量与纯函数。
  - `graph.py` 删除这些定义，改为从 `model_helpers` 导入；旧路径
    `graph._rate_limit_delay` / `graph.TRANSIENT_RETRIES` 等仍可用。
  - `test_rate_limit_retry_v38.py` 的 `no_wait` 改为 patch
    `model_helpers.RATE_LIMIT_BASE_DELAY_SECONDS`（函数已不在 graph 模块）。
- 明确未实现：
  - `AgentSession` 类本身、speculation/steer/guardian 辅助仍在 graph.py。
  - 各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/model_helpers.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除约 290 行辅助块，新增导入。
- `services/api/tests/test_rate_limit_retry_v38.py`：patch 目标随函数迁移。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import model_helpers` | **imports_ok** | 再导出对象同一 |
| `test_model_retry_fallback_v152 + test_output_budget_recovery_v396 + test_rate_limit_retry_v38 + test_reasoning_only_stream_v174` | **62 passed** | 429/transient/退路/续写 |
| 修正 patch 目标后复跑 | **67 passed** | fallback/截断/重试/续写 |
| 全量（首轮） | **2 failed** | `test_stream_fallback_budget_v173` patch 仍指向 graph |
| 全量（修正后） | **5176 passed / 24 skipped / 3 deselected** | 15:49，`logs/pytest-arch02r2-2026-11-28.log` |

## 风险与需要审查的点

- **测试 patch 目标**：凡 patch `graph.RATE_LIMIT_*` / `FALLBACK_TIMEOUT_SECONDS`
  / `TRANSIENT_RETRIES` 的测试都需改到 `model_helpers`；本轮已修三处。
- **AgentSession 仍未外移**：它依赖的辅助在减少，但 speculation/steer/guardian
  等仍是下一批。
- **全量已通过**：修正 patch 目标后 5176 passed。

## 建议人工验收

1. 真机跑一条 429/空流/输出截断任务，确认重试与退路行为不变。
2. 全量通过后，再搬 speculation/steer/guardian 或 AgentSession 本身。
