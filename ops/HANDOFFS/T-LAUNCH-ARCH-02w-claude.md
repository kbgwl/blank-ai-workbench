# T-LAUNCH-ARCH-02w 开发交接单

## 任务与范围

- 已实现：收尾节点主体外移。新增 `services/agent/nodes/summarize.py`（513 行），
  承接 `_summarize_result_body`、`_quarantine_scratch`、
  `_externalize_workspace_state`、`_list_only_summary`、`_snapshot_changed_paths`、
  `_settle_background_subagents`、`_enforce_no_false_claim` 及其常量与
  `_enforce_action_claim` / `_acted_successfully` / `_validation_prompt_block` /
  `_report_prompt`。
- 保留在 `graph.py`：`summarize_result_node`（Stop 钩子入口）及
  `_stop_hook_gate` / `_stop_hook_cap` / `_running_background_tasks`，
  避免把钩子上下文收集器一并拖出；graph.py 3,829 → **3,322 行**。
- 明确未实现：`create_plan`、`execute_action` 节点、`graph_builder` 仍在
  `graph.py`；Stop 钩子函数未外移。

## 修改内容

- `services/api/src/blank_api/services/agent/nodes/summarize.py`：新增，函数体
  与原实现逐行一致；仅新增导入。
- `services/api/src/blank_api/services/agent/graph.py`：删除上述定义，改为导入
  `_summarize_result_body` / `_quarantine_scratch` / `_list_only_summary` /
  `_enforce_no_false_claim` / `NO_ACTION_FACT`；保留旧名兼容。
- `services/api/tests/test_workspace_state_externalize_v169.py`：`_settle_background_subagents`
  的 monkeypatch 目标改为 `nodes.summarize`。
- `services/api/tests/mutation_battery_workspace_state_v169.py`：变异 A 的目标
  文件改为 `nodes/summarize.py`（该电池 H–L 条目在更早的 prompts 外移后已过期，
  属于既有问题，本卡不扩大范围修复）。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok True True True True** | 五个兼容名全部指向新模块 |
| `pytest` 收尾/交付/工作区/钩子 5 文件 | **71 passed** | 24.88s |
| `pytest` review/summarize/交付/工作区/钩子/验收相关 18 文件 | **367 passed** | 85.31s |
| 全量（排除 3 项 browser 环境红） | **5176 passed / 24 skipped / 3 deselected** | 16:39，`logs/pytest-arch02vw-2026-11-29.log` |

## 风险与需要审查的点

- `summarize_result_node` 仍在 graph.py，只把主体函数移出；Stop 钩子行为与调用
  顺序未变。
- `_enforce_no_false_claim` / `NO_ACTION_FACT` 仍从 graph 可导入（测试在用）。
- 变异电池 A 的目标已随迁；其余过期条目是 ARCH-02 早期既有问题，建议单独开卡
  修电池，不要在本卡顺手改。

## 建议人工验收

1. 抽查一个执行型任务，确认交付正文、验收 JSON、`.blank` 清场与快照差异事件
   与拆分前一致。
2. 跑一次 `tests/mutation_battery_workspace_state_v169.py` 中变异 A（可单独手工
   验证锚点存在），确认新目标文件下变异仍如期红。
