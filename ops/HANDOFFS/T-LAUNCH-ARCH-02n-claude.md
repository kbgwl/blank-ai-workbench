# T-LAUNCH-ARCH-02n 开发交接单（AgentState 外移）

## 任务与范围

graph 深度拆分：把 LangGraph 共享状态 `AgentState` 从 `graph.py` 移到
`agent/state.py`，为后续节点拆分解除对 6k 行模块的依赖。

- 已实现：
  - 新增 `services/agent/state.py`，容纳 `AgentState` TypedDict。
  - `graph.py` 删除该定义，改为从 `state` 导入；旧路径 `graph.AgentState`
    仍可用。
  - `graph.py` 移除不再使用的 `TypedDict` 导入。
- 明确未实现：
  - `AgentSession`、各节点、`turn_reminders` 仍在 graph.py。
  - 其余 graph 拆分未动。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/state.py`。
- `services/api/src/blank_api/services/agent/graph.py`：删除类定义与无用导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import state` | **imports_ok** | 同一个 AgentState 对象 |
| `test_agent_v04 + test_plan_workflow_v397 + test_agent_continuation_v25 + test_prompt_layers_v499` | **55 passed** | 图状态、计划、续跑、Prompt |
| 全量 | 未跑（类型定义外移，不改运行时） | — |

## 风险与需要审查的点

- **纯类型定义**：无运行时行为变化；旧导入路径保留。
- **全量未复跑**：上一卡 02m 分段全量已绿；本卡只移动 TypedDict，建议在下一批
  节点拆分后统一复跑。
- **AgentSession 仍是瓶颈**：它是节点拆分的下一个硬依赖。

## 建议人工验收

1. 真机跑一条计划/执行/审批恢复任务，确认状态键与检查点兼容。
2. 全量通过后，再拆 `turn_reminders` 或 `AgentSession` 的独立方法。
