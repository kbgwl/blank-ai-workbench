# T-LAUNCH-ARCH-02o 开发交接单（对话提醒与工具调用形状外移）

## 任务与范围

graph 深度拆分：把对话侧提醒与工具调用形状读取移到 `agent/reminders.py`。

- 已实现：
  - 新增 `services/agent/reminders.py`，容纳 `TODO_TURNS_SINCE_WRITE`、
    `TODO_TURNS_BETWEEN_REMINDERS`、`tool_call_name()`、`tool_call_args()`、
    `_turns_since_tool()`、`turn_reminders()`。
  - `graph.py` 删除这些定义，改为从 `reminders` 导入；旧路径
    `graph.turn_reminders` / `graph.tool_call_name` / 常量仍可用。
- 明确未实现：
  - `AgentSession`、各节点仍在 graph.py。
  - `attach_vision_images`、`_insert_handoff` 等仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/reminders.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除 6 个符号定义。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import reminders` | **imports_ok** | 再导出对象同一 |
| `test_plan_workflow_v397 + test_agent_v04 + test_agent_continuation_v25` | **51 passed** | 计划提醒、待办催办、图主路径 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 12:53，`logs/pytest-arch02no-a-2026-11-28.log` |
| 分段全量 M–Z | **3169 passed / 24 skipped** | 16:51，`logs/pytest-arch02no-b-2026-11-28.log` |
| 合计 | **5172 passed / 24 skipped / 3 deselected** | 全量绿 |

## 风险与需要审查的点

- **依赖方向**：`reminders` 依赖 `plan_mode`、`permissions.MODE_PLAN`，无循环导入。
- **行为逐字保留**：提醒顺序、阈值、计划模式分支与工具名读取均未改。
- **全量已通过**：与 02n 同批，分段合计 5172 passed。

## 建议人工验收

1. 真机进入计划模式/退出计划模式/久未更新待办，确认提醒文案与频次不变。
2. 全量通过后，再评估 `AgentSession` 或节点拆分。
