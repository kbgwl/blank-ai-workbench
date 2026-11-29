# T-LAUNCH-ARCH-02y 开发交接单

## 任务与范围

- 已实现：执行节点整体外移。新增 `services/agent/nodes/execute.py`（2,401 行），
  承接 `execute_action_node` 及其完整依赖簇：
  - 执行循环与并发：`_execute_all`、`_dispatch`、`_settle_goal`、
    `_parallel_ok`、`_write_path`、`_parallel_write_ok`、`_tool_schema`；
  - 决策/审批/提问门：`_approval_gate`、`_question_gate`、`_denial_reason`、
    `_remember_assumptions`、`_assumption_key`；
  - 钩子与回执：`_HookPlan`、`_scan_pre_tool_hooks`、`_tightened_input`、
    `_collect_hook_context`、`_tool_hook_fields`、`_hook_tool_response`、
    `_append_tool_response`、`_overflow_writer`；
  - 事实门与重放：`_FactGate`、`_plan_fact_gate`、`_settle_fact_gate`、
    `_replayed_tool_results`、`_PlannedCall`；
  - 常量与思考提示：`DEEP_THINK_TOKENS`、`MAX_THINK_NUDGES`、
    `MAX_REMEDIATION_ROUNDS`、`MAX_ACT_NUDGES`、`MODE_TOOL_NAMES`、
    `OVERFLOW_DIR/KEEP`、`MUTATING_TOOL_NAMES`、`think_overrun_note`。
- graph.py 2,978 → **764 行**；旧导入路径全部保留（测试与 runtime 仍在用）。
- 明确未实现：`assumption_ledger`、`_with_delivery_notes`、Stop 钩子、
  `summarize_result_node`、路由与 `build_agent_graph` 仍在 graph.py。

## 修改内容

- `services/api/src/blank_api/services/agent/nodes/execute.py`：新增，函数体逐行迁移；
  仅新增导入头。
- `services/api/src/blank_api/services/agent/graph.py`：删除上述定义；从
  `nodes.execute` 导入执行节点及兼容名（`_approval_gate`、`_append_tool_response`、
  `_PlannedCall`、`_plan_fact_gate`、`_settle_fact_gate`、`_collect_hook_context`、
  `_remember_assumptions`、`_assumption_key`、`_denial_reason`、`_tightened_input`、
  `_overflow_writer`、`OVERFLOW_KEEP`、`DEEP_THINK_TOKENS`、
  `MAX_REMEDIATION_ROUNDS`、`think_overrun_note`）。
- 测试 patch 目标随迁（函数全局变量已在新模块）：
  - `test_parallel_writes_v4`：`_dispatch` / `feature_enabled` → `nodes.execute`；
  - `test_terminal_payload_v433`：`_execute_all` → `nodes.execute`；
  - `test_guardian_trail_v51`、`test_hook_events_v52`、`test_persona_denial_v428`、
    `test_unknown_gate_node_v147`、`test_unknown_kinds_v148`：`interrupt` →
    `nodes.execute`；
  - `test_approval_card_v101`：运行时 `approval_options` spy 与静态发卡点文件集合
    改为 `execute.py`。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok True ×5** | 执行节点与主要兼容名均指向新模块 |
| 执行/审批/钩子/未知/并发/重放相关 23 文件 | **286 passed** | 64.24s |
| 全量首轮 | **5175 passed / 1 failed** | 源码静态断言仍读 graph.py |
| `pytest tests/test_v165_phase4_modes.py` | **13 passed** | 断言改读 `nodes/execute.py` 后复绿 |
| 全量（修正后） | **5176 passed / 24 skipped / 3 deselected** | 15:59，`logs/pytest-arch02y3-2026-11-29.log`（首次复跑 `arch02y2` 被系统低内存中止，无结论） |

## 风险与需要审查的点

- 这是最大的一刀（2,401 行）；函数体按 AST 行范围原样迁移，未改逻辑。
- 兼容面较大：graph 仍导出执行簇的测试用名字；但这些名字的函数归属已是
  `nodes.execute`，monkeypatch 必须指向新模块——本卡已同步 7 个测试文件。
- `_collect_hook_context` 被留在 graph 的 Stop 钩子复用，通过导入共享同一实现。
- `MODE_TOOL_NAMES` / `READONLY_TOOLS` 等常量的导入方均已核对。
- 首轮全量唯一红是 `test_v165_phase4_modes` 的**源码静态断言**仍读 `graph.py`；
  已改为读 `nodes/execute.py`（被测接线确实在那里），修正后该文件 13 passed。

## 建议人工验收

1. 抽查一次带审批卡与一次带提问卡的任务，确认中断/恢复链路不变。
2. 抽查一次并发写与一次崩溃续跑，确认事件顺序、identity 与回执一致。
3. 确认 `from blank_api.services.agent.graph import execute_action_node` 等旧导入
   仍可用。
