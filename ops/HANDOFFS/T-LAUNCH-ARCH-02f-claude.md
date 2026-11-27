# T-LAUNCH-ARCH-02f 开发交接单（审查范围与 done_when 对账外移）

## 任务与范围

继续 `ARCH-02`：把审查输入边界与 `done_when` 对账从 `graph.py` 移到独立模块。

- 已实现：
  - 新增 `services/agent/review.py`，容纳 `_review_scope_detail()`、
    `_review_scope()`、`_DONE_MET`、`_same_criterion()`、
    `_review_done_when()`。
  - `graph.py` 删除这些定义，改为从 `review` 导入；旧路径
    `graph._review_scope` / `graph._review_done_when` 等仍可用。
- 明确未实现：
  - `review_result_node()` 仍依赖 `AgentSession` 与事件记录，留在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/review.py`
  （只读工具回执 + git 范围 + 纯文本对账）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 5 个符号定义，新增对 `review` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import review` | **imports_ok** | 再导出对象同一 |
| `test_review_scope_v427 + test_delivery_changed_paths_v488 + test_delivery_incomplete_v489 + test_delivery_unverified_v479 + test_ui_delivery_gate_v492` | **64 passed** | 范围换算、done_when、交付闸门 |
| 全量 | 未跑（本轮只动纯函数；ARCH-02 收口时已跑过一次全量） | — |

## 风险与需要审查的点

- **依赖方向**：`review` 依赖 `git_scope`，无反向依赖，无循环导入。
- **行为逐字保留**：路径去重顺序、计数口径、证据截断与未证明判定均未改。
- **graph.py 仍很大**：不要据此宣称完整 ARCH-02 拆分完成。
- **全量未跑**：本轮改动后如进入下一阶段，建议再跑一次全量。

## 建议人工验收

1. 真机跑一条带 `done_when` 的任务，确认审查范围与未证明条件与之前一致。
2. 全量通过后，再评估 UI gate 或节点/AgentState 的拆分。
