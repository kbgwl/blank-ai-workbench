# T-LAUNCH-ARCH-02s 开发交接单（插话与守护审阅外移）

## 任务与范围

`AgentSession` 拆分的第三刀：把运行中插话与守护审阅从 graph.py 移出。

- 已实现：
  - 新增 `services/agent/session_actions.py`，容纳 `drain_steer()`、
    `guardian_review_of()`、`guardian_reviews_for()`。
  - `graph.py` 删除这些定义，改为从 `session_actions` 导入；旧路径
    `graph.drain_steer` / `graph.guardian_review_of` 等仍可用。
- 明确未实现：
  - `AgentSession` 类本身、speculation 辅助仍在 graph.py。
  - 各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/session_actions.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除 3 个函数，新增导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import session_actions` | **imports_ok** | 再导出对象同一 |
| `test_commands_v46 + test_guardian_trail_v51 + test_guardian_v12` | **73 passed** | 插话抽干、守护审阅轨迹 |
| 全量 | 未跑（纯函数外移） | — |

## 风险与需要审查的点

- **依赖方向**：`session_actions` 依赖 `hooks`、`notifications` 与事件表，
  无循环导入。
- **行为逐字保留**：游标推进、钩子否决、延迟统计与审阅投影均未改。
- **全量未跑**：需复跑全量。

## 建议人工验收

1. 真机运行中插话 + 守护审阅，确认消息注入与轨迹条目不变。
2. 全量通过后，再搬 speculation 或 AgentSession 本身。
