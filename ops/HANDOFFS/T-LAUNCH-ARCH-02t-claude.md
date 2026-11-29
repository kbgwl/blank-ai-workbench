# T-LAUNCH-ARCH-02t 开发交接单（AgentSession 外移）

## 任务与范围

`AgentSession`/节点拆分的关键一刀：把 `AgentSession` 类整体从 graph.py 移到
`agent/session.py`。

- 已实现：
  - 新增 `services/agent/session.py`（约 1,686 行），容纳 `AgentSession`、
    `EMPTY_RESPONSE_NUDGE`、`_never_cancelled`。
  - `graph.py` 删除类与两个符号，改为从 `session` 导入；旧路径
    `graph.AgentSession` / `graph.EMPTY_RESPONSE_NUDGE` 仍可用。
  - 依赖全部来自已拆模块（model_helpers/session_actions/speculation/
    chat_history/reminders 等），无循环导入。
- 明确未实现：
  - 各节点（create_plan/execute_action/validate/review/summarize）仍在 graph.py。
  - graph_builder/gates/recovery 的节点级拆分尚未完成。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/session.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除 `AgentSession`、
  `EMPTY_RESPONSE_NUDGE`、`_never_cancelled`（约 1,650 行），新增导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import session` | **imports_ok** | 同一个 AgentSession 对象 |
| `test_agent_v04 + continuation + stream_output + rate_limit + budget + commands + parity + guardian` | **161 passed** | 会话主路径 |
| 全量（首轮） | **4 failed** | retry-after 的 asyncio patch 与唤醒文案仍指向 graph |
| 修正后复跑 | **14 passed** | retry-after + 文案漂移 |
| 全量（修正后） | **5176 passed / 24 skipped / 3 deselected** | 28:16，`logs/pytest-arch02t2-2026-11-29.log` |

## 风险与需要审查的点

- **循环导入**：已验证 session.py 可独立导入，graph 再导出正常。
- **模块体积**：session.py 1,686 行，仍是后续方法拆分的对象；但 graph 已从
  9,457 降到约 **4,208 行**。
- **测试 patch/文案目标**：`test_retry_after_v39` 的 asyncio 注入改到
  `agent.session`；`test_realmodel_device_v120` 的唤醒文案检查改到
  `session.py`。其余全量失败需以此类推排查。
- **全量已通过**：修正后 5176 passed。

## 建议人工验收

1. 真机跑计划/执行/审批恢复/流式/限流任务，确认会话行为不变。
2. 全量通过后，再拆节点或 graph_builder。
