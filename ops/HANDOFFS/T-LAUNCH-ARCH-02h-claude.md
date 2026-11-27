# T-LAUNCH-ARCH-02h 开发交接单（闸门打回与结算外移）

## 任务与范围

继续 `ARCH-02`：把人工闸门打回后的计划重开与记账从 `graph.py` 移到
`agent/recovery.py`。

- 已实现：
  - 新增 `services/agent/recovery.py`，容纳 `rewind_plan_for_gate()`、
    `rewind_gate_settlement()`、`settlement_records()`。
  - `graph.py` 删除这些定义，改为从 `recovery` 导入；旧路径
    `graph.rewind_plan_for_gate` / `graph.rewind_gate_settlement` /
    `graph.settlement_records` 仍可用。
  - `graph.py` 移除不再使用的 `rewind_to_step` 导入（已随模块外移）。
- 明确未实现：
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。
  - 其余 recovery/checkpoint 逻辑尚未拆分。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/recovery.py`
  （计划重开 + hook 上下文/事件流结算）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 3 个函数与 1 个无用导入，新增对 `recovery` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import recovery` | **imports_ok** | 再导出对象同一 |
| `test_rewind_gate_v483 + test_scenarios_v153 + test_plan_and_hooks + test_agent_continuation_v25` | **60 passed** | 打回/结算/计划/续跑 |
| 分段全量（与 02i 同批） | **5164 passed / 24 skipped / 3 deselected** | A 2003 + B 3161，见 `logs/pytest-arch02hi-*.log` |

## 风险与需要审查的点

- **依赖方向**：`recovery` 只依赖 `services.plan.rewind_to_step`，无循环导入。
- **行为逐字保留**：返回形状、directive 文案、事件类型与 payload 均未改。
- **graph.py 仍很大**：不要据此宣称完整 ARCH-02 拆分完成。
- **全量为分段执行**：两段文件集互补，合计覆盖全部测试文件。

## 建议人工验收

1. 真机点一次「打回到第 N 步」，确认计划重开、时间线事件与模型提示不变。
2. 全量通过后，再评估节点/AgentState 或 ARCH-07。
