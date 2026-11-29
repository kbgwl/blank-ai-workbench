# T-LAUNCH-ARCH-02z 开发交接单

## 任务与范围

- 已实现：graph.py 最终收薄。
  - 新增 `services/agent/builder.py`（154 行）：`MAX_REVIEW_ROUNDS`、五个
    `route_after_*`、`edge`、`build_agent_graph`。
  - Stop 钩子与收尾节点入口（`STOP_HOOK_DEFAULT_CAP`、`_stop_hook_cap`、
    `_running_background_tasks`、`_stop_hook_gate`、`summarize_result_node`）
    并入 `services/agent/nodes/summarize.py`（651 行）。
  - `graph.py` 764 → **514 行**，其中约 370 行是导入兼容层；保留
    `build_agent_graph`、路由、Stop 钩子、收尾节点的同名导入，旧路径不变。
- 明确未实现：`assumption_ledger`、`_with_delivery_notes` 仍留在 graph.py
  （runtime/测试直接引用），不再追求继续外移。

## 修改内容

- `services/api/src/blank_api/services/agent/builder.py`：新增，路由与图构建原样迁移。
- `services/api/src/blank_api/services/agent/nodes/summarize.py`：追加 Stop 钩子与
  `summarize_result_node`；新增 `nodes.execute._collect_hook_context`、
  `transitions.emit_transition`、`hooks` 相关导入。
- `services/api/src/blank_api/services/agent/graph.py`：删除上述定义，改为从
  `builder` / `nodes.summarize` 导入；`MAX_REVIEW_ROUNDS` 从 builder 再导出。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok True ×5** | 路由、图构建、Stop 钩子、收尾节点、常量均指向新位置 |
| 路由/Stop/收尾相关 13 文件 | **171 passed** | 22.42s |
| 全量（排除 3 项 browser 环境红） | **5176 passed / 24 skipped / 3 deselected** | 16:04，`logs/pytest-arch02z-2026-11-29.log` |

## 风险与需要审查的点

- 路由函数与 `build_agent_graph` 是逐行迁移，仅改导入；`edge` 的记账语义未动。
- `summarize_result_node` 仍在 `nodes/summarize.py` 内调用 `_stop_hook_gate`，
  与主体函数同模块，调用顺序不变。
- graph.py 仍保留两个 runtime 直接引用的函数和一个较大的兼容导入区；这是
  刻意的稳定 API 面，不再继续搬。
- 若后续新增节点，应加在 `nodes/` 并在 `builder.py` 接线，避免 graph.py 重新膨胀。

## 建议人工验收

1. 跑一个完整任务，确认节点跳转事件（`agent.transition`）与 Stop 钩子拦截
   行为不变。
2. 确认 `from blank_api.services.agent.graph import build_agent_graph` 等旧导入可用。
3. 人工验收后标记 DONE。
