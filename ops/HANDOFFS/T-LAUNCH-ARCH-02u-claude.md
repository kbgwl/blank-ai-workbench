# T-LAUNCH-ARCH-02u 开发交接单

## 任务与范围

- 已实现：节点级拆分第一刀——验证节点与审批身份/跳转辅助外移。
  - 新增 `services/agent/nodes/validation.py`（426 行）：`_ask_run_tests_approval`、
    `_run_validation_body`、`run_validation_node`。
  - 新增 `services/agent/approval.py`（53 行）：`approval_resource_path`、
    `approval_identity`、`approval_ttl_seconds`。
  - 新增 `services/agent/transitions.py`（24 行）：`_decision`、`emit_transition`。
  - `graph.py` 保留同名导入，旧调用路径不变；行数 4,208 → **3,997 行**。
  - 补交 `services/agent/speculation.py`：ARCH-02t 提交的 `session.py` 已引用它，
    但该文件当时漏追踪，单提交无法独立运行；本卡一并提交恢复。
- 明确未实现：`create_plan`、`execute_action`、`review_result`、`summarize_result`
  节点与 `graph_builder` 仍在 `graph.py`。

## 修改内容

- `services/api/src/blank_api/services/agent/graph.py`：删除上述函数定义，改为从
  `approval` / `transitions` / `nodes.validation` 导入；恢复 `_call_identity`
  （它依赖本地 `_call_key`，不属于纯审批函数）。
- `services/api/src/blank_api/services/agent/approval.py`：新增，纯函数，不依赖图或会话。
- `services/api/src/blank_api/services/agent/transitions.py`：新增，只读会话。
- `services/api/src/blank_api/services/agent/nodes/__init__.py`：新增包说明。
- `services/api/src/blank_api/services/agent/nodes/validation.py`：新增，承接验证节点。
- `services/api/src/blank_api/services/agent/speculation.py`：补交遗漏文件。
- `services/api/tests/test_approval_card_v101.py`：静态对账的发卡点文件集合加入
  `validation.py`。
- `services/api/tests/test_validation_approval_identity_v101.py`：`interrupt` 的
  monkeypatch 目标改为 `nodes.validation`。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok True True** | `graph.run_validation_node` 与 `graph.approval_identity` 均指向新模块 |
| `pytest tests/test_approval_card_v101.py tests/test_validation_gate.py tests/test_goal_checks_v490.py tests/test_ui_delivery_gate_v492.py tests/test_autorepair_verdict_v112.py` | **95 passed** | 19.86s |
| `pytest tests/test_validation_approval_identity_v101.py` | **7 passed** | 0.21s |
| 节点/审批/跳转相关全量筛选（12 个文件） | **358 passed** | 89.43s |
| 全量（排除 3 项 browser 环境红） | **5176 passed / 24 skipped / 3 deselected** | 16:30，`logs/pytest-arch02u-2026-11-29.log` |

## 风险与需要审查的点

- `nodes/validation.py` 用具体 `AgentSession` 类型导入；`approval.py` / `transitions.py`
  用 `Any`，避免图与会话的循环依赖。导入链已实测通过。
- `graph.py` 的 `_call_identity` 保留原位：它同时依赖会话上下文与 `_call_key`，
  强行外移会把 `_call_key` 一起带走，扩大本卡范围且收益低。
- 补交 `speculation.py` 是修复既有提交的完整性缺口，不改变行为。
- 静态发卡点断言从 `{graph.py, gateway.py}` 扩为 `{graph.py, gateway.py, validation.py}`；
  新增发卡点仍会被这条校对拦住。

## 建议人工验收

1. 确认 `from blank_api.services.agent.graph import run_validation_node, approval_identity`
   仍可用，旧调用方无需迁移。
2. 抽查一次需要 `run_tests` 审批的任务，确认卡面仍带完整身份、事件链顺序不变。
3. 全量结果出来后确认 5176+ 绿，再标记 DONE。
