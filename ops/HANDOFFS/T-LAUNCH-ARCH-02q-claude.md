# T-LAUNCH-ARCH-02q 开发交接单（会话纯辅助外移）

## 任务与范围

`AgentSession`/节点拆分的第一刀：把会话直接使用的纯辅助函数移出 graph.py。

- 已实现：
  - 新增 `services/agent/session_helpers.py`，容纳 `tool_profile()`、
    `filter_specs_by_turn_state()`、`role_for_node()`、`_tokens_spent()`、
    `DELEGATE_TOOLS`、`_delegated_usage()`。
  - `graph.py` 删除这些定义，改为从 `session_helpers` 导入；旧路径
    `graph.tool_profile` / `graph._delegated_usage` 等仍可用。
  - 清理 graph 中不再使用的 `LIGHT`、`PROFILE_FULL`、`PROFILE_LEAN` 导入。
- 明确未实现：
  - `AgentSession` 类本身仍在 graph.py。
  - 限流/continuation 辅助、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/session_helpers.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除 6 个符号定义与 3 个导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import session_helpers` | **imports_ok** | 再导出对象同一 |
| `test_prompt_layers_v499 + test_agent_roles + test_claude_send_message_v30 + test_tool_budget_v427` | **20 passed** | 工具视图、角色、委派用量 |
| 全量 | 未跑（纯函数外移） | — |

## 风险与需要审查的点

- **依赖方向**：`session_helpers` 依赖 `router.LIGHT` 与 `registry` 档位常量，
  无循环导入。
- **行为逐字保留**：档位判断、Skill 工具过滤、角色映射与委派用量剔除均未改。
- **AgentSession 仍在 graph**：下一步才搬类本身，需要连同限流/continuation 辅助一起。

## 建议人工验收

1. 真机跑一条多角色/子代理任务，确认工具视图与用量记账不变。
2. 全量通过后，再搬 `AgentSession` 与其余辅助。
