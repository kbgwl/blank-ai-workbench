# T-LAUNCH-ARCH-02l 开发交接单（系统通知渲染外移）

## 任务与范围

继续 `ARCH-02`：把系统通知/历史归属的纯文本拼装从 `graph.py` 移到
`agent/notifications.py`。

- 已实现：
  - 新增 `services/agent/notifications.py`，容纳 `authored()`、
    `render_hook_context()`、`render_subagent_notifications()`、
    `render_shell_notifications()`、`_monitor_span_hint()`、
    `render_monitor_notifications()`、`render_workflow_notifications()`、
    `render_subagent_settlement()`、`_subagent_settle_note()`、
    `_with_subagent_note()`。
  - `graph.py` 删除这些定义，改为从 `notifications` 导入；旧路径
    `graph.render_shell_notifications` / `graph.authored` 等仍可用。
  - `graph.py` 移除不再使用的 `SYSTEM_EVENT_HEADER` 导入。
- 明确未实现：
  - `_settle_background_subagents()` 仍依赖 `AgentSession`，留在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/notifications.py`。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 10 个函数与 1 个无用导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import notifications` | **imports_ok** | 再导出对象同一 |
| `test_background_shell_v31 + test_monitor_tool_v38 + test_system_notice_authority_v427 + test_workflow_tool_v36 + test_retention_v25 + test_adaptive_effort_v400` | **119 passed** | 命令/监控/子代理/工作流通知与历史归属 |
| 全量（排除 3 项 browser 环境红） | **5164 passed / 24 skipped / 3 deselected** | 20:10，`logs/pytest-arch02l-2026-11-27.log` |

## 风险与需要审查的点

- **依赖方向**：`notifications` 只依赖 `notices.SYSTEM_EVENT_HEADER`，无循环导入。
- **行为逐字保留**：通知文案、截断长度、字节区间提示均未改。
- **graph.py 仍很大**（约 6.7k 行）：不要据此宣称完整 ARCH-02 拆分完成。
- **全量已通过**：单次全量 5164 passed，覆盖本切片。

## 建议人工验收

1. 真机跑一条后台命令 + monitor + 子代理任务，确认系统通知文案与之前一致。
2. 全量通过后，再评估 `_summarize_result_body` 或 AgentState 的拆分。
