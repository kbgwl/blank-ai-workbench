# T-LAUNCH-ARCH-02j 开发交接单（验证门禁外移）

## 任务与范围

继续 `ARCH-02`：把验证节点的两个硬门禁从 `graph.py` 移到
`agent/gates.py`，对应计划中的 `agent/gates.py`。

- 已实现：
  - 新增 `services/agent/gates.py`，容纳 `MAX_REPAIR_ROUNDS`、
    `_MACHINE_CHECK_TYPES`、`_apply_goal_checks()`、
    `_apply_ui_verification_gate()`。
  - `graph.py` 删除这些定义，改为从 `gates` 导入；旧路径
    `graph.MAX_REPAIR_ROUNDS` / `graph._apply_goal_checks` /
    `graph._apply_ui_verification_gate` 仍可用。
  - `graph.py` 清理随之无用的 `run_done_checks` 与 `ui_gate` 纯函数导入。
- 明确未实现：
  - `run_validation_node()`、审批门、问题门、审查节点仍在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/gates.py`
  （机器验收判据 + 前端自检门禁）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 1 个常量、1 个集合、2 个门禁函数与 3 处无用导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import gates` | **imports_ok** | 再导出对象同一 |
| `test_goal_checks_v490 + test_ui_delivery_gate_v492 + test_page_check_v478 + test_validation_gate + test_autorepair_verdict_v112 + test_product_gaps_ui_v166 + test_delivery_unverified_v479` | **101 passed** | 机器判据、前端闸门、修复回路 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 09:14，`logs/pytest-arch02j-a-2026-11-27.log` |
| 分段全量 M–Z | **3161 passed / 24 skipped** | 10:10，`logs/pytest-arch02j-b-2026-11-27.log` |
| 合计 | **5164 passed / 24 skipped / 3 deselected** | 与历史全量口径一致 |

## 风险与需要审查的点

- **依赖方向**：`gates` 依赖 `planner.repair_hint`、`verifier.run_done_checks`、
  `ui_gate` 与 `ui_smoke`，无反向依赖，无循环导入。
- **行为逐字保留**：状态字段、事件类型、修复轮次计数与提示文案均未改。
- **graph.py 仍很大**：不要据此宣称完整 ARCH-02 拆分完成。
- **全量为分段执行**：两段文件集互补，合计覆盖全部测试文件。

## 建议人工验收

1. 真机跑一条 done_when 不达标的前端任务，确认仍回执行节点修复并记录事件。
2. 全量通过后，再评估节点/AgentState 或其余 Phase 2 项。
