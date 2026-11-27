# T-LAUNCH-ARCH-02g 开发交接单（前端交付闸门判定外移）

## 任务与范围

继续 `ARCH-02`：把前端交付闸门的纯判定从 `graph.py` 移到独立模块。

- 已实现：
  - 新增 `services/agent/ui_gate.py`，容纳 `_UI_EXTENSIONS`、
    `_UI_SCRIPT_EXTENSIONS`、`_UI_HINTS`、`_UI_IGNORED_PARTS`、
    `_BROWSER_UNAVAILABLE_MARKS`、`_norm_rel()`、`_same_rel()`、
    `_ui_changed_paths()`、`_browser_rows_after_last_ui_change()`、
    `_browser_unavailable()`、`_ui_verification_problem()`。
  - `graph.py` 删除这些定义，改为从 `ui_gate` 导入；旧路径
    `graph._ui_changed_paths` / `graph._ui_verification_problem` 等仍可用。
- 明确未实现：
  - `_apply_ui_verification_gate()` 仍依赖 `AgentSession` 与事件记录，留在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/ui_gate.py`
  （只读工具结果 + 路径判定）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除上述常量与函数，新增对 `ui_gate` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import ui_gate` | **imports_ok** | 再导出对象同一 |
| `test_ui_delivery_gate_v492 + test_page_check_v478 + test_delivery_unverified_v479 + test_delivery_incomplete_v489 + test_delivery_snapshots_v153` | **54 passed** | 前端改动识别、browser_check 闸门 |
| 全量 | 未跑（纯函数外移；下一阶段前复核） | — |

## 风险与需要审查的点

- **依赖方向**：`ui_gate` 依赖 `git_scope` 与 `validation_facts`，无反向依赖。
- **行为逐字保留**：扩展名集合、提示词、排除目录、错误文案均未改。
- **graph.py 仍很大**：不要据此宣称完整 ARCH-02 拆分完成。
- **全量未跑**：本轮改动后进入下一阶段前建议跑一次全量。

## 建议人工验收

1. 真机改一个 `.tsx` 文件但不跑 browser_check，确认交付仍被闸门拦下。
2. 全量通过后，再评估节点/AgentState 或 ARCH-03。
