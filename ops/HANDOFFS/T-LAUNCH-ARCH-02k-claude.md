# T-LAUNCH-ARCH-02k 开发交接单（收尾交付与闭合记录外移）

## 任务与范围

继续 `ARCH-02`：把收尾交付（四行正文、结构化负载、闭合记录、缺口说明）从
`graph.py` 移到 `agent/closure_delivery.py`。

- 已实现：
  - 新增 `services/agent/closure_delivery.py`，容纳 `_workspace_root()`、
    `_write_closure()`、`_delivery_text()`、`_delivery_payload()`、
    `_validation_note()`、`_with_placeholder_note()`。
  - `graph.py` 删除这些定义，改为从 `closure_delivery` 导入；旧路径
    `graph._delivery_text` / `graph._workspace_root` 等仍可用。
  - `graph.py` 清理不再使用的 `closure_mod`、`delivery_dict`、
    `render_delivery` 与 `describe_placeholders` 导入。
- 明确未实现：
  - `_summarize_result_body()`、`_quarantine_scratch()`、
    `_externalize_workspace_state()` 仍是节点逻辑，留在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/closure_delivery.py`。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 6 个函数与 4 处无用导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import closure_delivery` | **imports_ok** | 再导出对象同一 |
| `test_delivery_changed_paths_v488 + test_delivery_scratchpad_v168 + test_delivery_unverified_v479 + test_delivery_incomplete_v489 + test_delivery_snapshots_v153 + test_v164_gui_closure` | **58 passed** | 交付正文、闭合记录、GUI 收尾 |
| 全量（排除 3 项 browser 环境红） | **5164 passed / 24 skipped / 3 deselected** | 20:01，`logs/pytest-arch02k-2026-11-27.log` |

## 风险与需要审查的点

- **依赖方向**：`closure_delivery` 依赖 `closure`、`delivery`、`delivery_facts`、
  `placeholders`，无反向依赖，无循环导入。
- **行为逐字保留**：四行文案、闭合记录字段、占位提示与缺口说明均未改。
- **graph.py 仍很大**：不要据此宣称完整 ARCH-02 拆分完成。
- **全量已通过**：单次全量 5164 passed，覆盖本切片。

## 建议人工验收

1. 真机跑一条有改动的任务，确认四行交付、闭合记录与占位提示不变。
2. 全量通过后，再评估 `_summarize_result_body` 或节点/AgentState 的拆分。
