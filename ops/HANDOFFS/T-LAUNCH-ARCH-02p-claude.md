# T-LAUNCH-ARCH-02p 开发交接单（对话历史操作外移）

## 任务与范围

graph 深度拆分：把对话历史的轻量操作移到 `agent/chat_history.py`。

- 已实现：
  - 新增 `services/agent/chat_history.py`，容纳 `attach_vision_images()`、
    `_insert_handoff()`、`_fork_history()`、`_last_user_text()`、
    `_effort_keyword_text()`。
  - `graph.py` 删除这些定义，改为从 `chat_history` 导入；旧路径
    `graph._fork_history` / `graph.attach_vision_images` 等仍可用。
- 明确未实现：
  - `AgentSession`、各节点仍在 graph.py。
  - `_overflow_writer`、`_append_tool_response` 仍依赖会话/溢出目录，留在原处。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/chat_history.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除 5 个函数。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import chat_history` | **imports_ok** | 再导出对象同一 |
| `test_claude_fork_v30 + test_image_passthrough_v427 + test_agent_continuation_v25 + test_agent_v04 + test_prompt_clock_v54` | **56 passed** | fork、图片、续跑、时钟 |
| 全量（排除 3 项 browser 环境红） | **5172 passed / 24 skipped / 3 deselected** | 18:17，`logs/pytest-arch02p-2026-11-28.log` |

## 风险与需要审查的点

- **依赖方向**：`chat_history` 依赖 `notifications.authored` 与
  `models.base.ChatMessage`，无循环导入。
- **行为逐字保留**：插入位置、fork 剪裁、最后一句用户文本与关键词扫描均未改。
- **全量已通过**：单次全量 5172 passed。

## 建议人工验收

1. 真机跑一条带图片、fork、交接笔记的任务，确认消息顺序与图片位置不变。
2. 全量通过后，再评估 `_overflow_writer`/`_append_tool_response` 或节点拆分。
