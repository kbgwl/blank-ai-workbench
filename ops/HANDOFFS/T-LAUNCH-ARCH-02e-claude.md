# T-LAUNCH-ARCH-02e 开发交接单（校验事实判定外移）

## 任务与范围

继续 `ARCH-02`：把校验通道的纯事实判定从 `graph.py` 移到独立模块。

- 已实现：
  - 新增 `services/agent/validation_facts.py`，容纳 `MUTATING_TOOLS`、
    `_ENVIRONMENT_MARKS`、`_environment_blocked()`、`_changed_paths()`、
    `_mutation_count()`、`_file_fingerprint()`、`_fingerprints()`、
    `_is_mutation()`、`_mutated_after()`、`_is_test_command()`、
    `_self_run_validation()`、`_tests_were_working()`、
    `_test_command_detected()`、`_skipped_validation()`。
  - `graph.py` 删除这些定义，改为从 `validation_facts` 导入；旧路径
    `graph._self_run_validation` / `graph._fingerprints` /
    `graph.MUTATING_TOOLS` 等仍可用。
  - `graph.py` 移除已无用的 `is_pytest_no_tests` 导入（使用方已随模块外移）。
- 明确未实现：
  - `_ask_run_tests_approval()`、`_run_validation_body()` 等仍依赖
    `AgentSession`，留在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/validation_facts.py`
  （纯工具结果/路径判定）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除上述定义与无用导入，新增对 `validation_facts` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import validation_facts` | **imports_ok** | 再导出对象同一 |
| `test_autorepair_verdict_v112 + test_validation_gate + test_delivery_unverified_v479 + test_product_gaps_ui_v166 + test_legacy_fixes_v162` | **100 passed** | 自测采纳、指纹、改动计数、跳过校验 |
| 全量 | 未跑（ARCH-02 系列收口时统一跑） | — |

## 风险与需要审查的点

- **依赖方向**：`validation_facts` 依赖 `git_scope._in_scratchpad` 与
  `tools.testing.is_pytest_no_tests`，均无反向依赖，无循环导入。
- **行为逐字保留**：正则、指纹策略、跳过原因与返回值均未改。
- **graph.py 仍很大**：不要据此宣称 ARCH-02 完成。
- **全量未跑**：ARCH-02 系列收口时必须跑全量。

## 建议人工验收

1. 真机跑一条「模型自写 `_selftest.js`」的任务，确认校验仍采纳自测结果。
2. 全量通过后，再评估 review/UI gate 或节点/AgentState 的拆分。
