# T-LAUNCH-ARCH-02m 开发交接单（首轮消息装配外移）

## 任务与范围

继续 graph 深度拆分：把首轮消息装配从 `graph.py` 移到 `agent/messages.py`。

- 已实现：
  - 新增 `services/agent/messages.py`，容纳 `clock_note()` 与
    `initial_messages()`（系统提示/仓库记忆/场景/技能/附件/历史/钩子上下文）。
  - `graph.py` 删除这两个定义，改为从 `messages` 导入；旧路径
    `graph.initial_messages` / `graph.clock_note` 仍可用。
- 明确未实现：
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。
  - `turn_reminders`、`_turns_since_tool` 等会话相关逻辑未动。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/messages.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除 2 个函数，新增导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import messages` | **imports_ok** | 再导出对象同一 |
| `test_agent_defs_v44 + test_agent_roles + test_env_profile_v412 + test_instructions_layers + test_persona_v428 + test_prompt_clock_v54 + test_two_scenes_v401` | **140 passed** | 首轮消息、分层指令、场景、时钟 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 13:22，`logs/pytest-arch02m-a-2026-11-28.log` |
| 分段全量 M–Z | **3169 passed / 24 skipped** | 17:02，`logs/pytest-arch02m-b-2026-11-28.log` |
| 合计 | **5172 passed / 24 skipped / 3 deselected** | 全量绿 |

## 风险与需要审查的点

- **依赖方向**：`messages` 依赖 `prompts`、`notifications`、`governance`，
  无反向依赖，无循环导入。
- **行为逐字保留**：拼接顺序、空行、截断长度与消息顺序均未改。
- **全量已通过**：分段合计 **5172 passed / 24 skipped / 3 deselected**。

## 建议人工验收

1. 真机发起一条带项目 AGENTS.md、场景、附件的任务，确认首轮消息顺序不变。
2. 全量通过后，再评估 `AgentState` 或 `turn_reminders` 的拆分。
