# T-LAUNCH-ARCH-02i 开发交接单（交付事实来源外移）

## 任务与范围

继续 `ARCH-02`：把四行交付与结构化负载的事实来源从 `graph.py` 移到
`agent/delivery_facts.py`。

- 已实现：
  - 新增 `services/agent/delivery_facts.py`，容纳 `_report_sections()`、
    `_change_facts()`、`_changes_after_validation()`、`_deleted_paths()`、
    `_delivery_facts()`。
  - `graph.py` 删除这些定义，改为从 `delivery_facts` 导入；旧路径
    `graph._delivery_facts` / `graph._report_sections` 等仍可用。
  - `graph.py` 移除不再使用的 `subprocess` 与 `DeliveryFacts` 导入。
- 明确未实现：
  - `_write_closure()`、`_snapshot_changed_paths()`、`_workspace_root()` 仍依赖
    `AgentSession`，留在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/delivery_facts.py`
  （结论/改动/验证的纯事实拼装）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 5 个函数与 2 个无用导入，新增对 `delivery_facts` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import delivery_facts` | **imports_ok** | 再导出对象同一 |
| `test_delivery_changed_paths_v488 + test_delivery_scratchpad_v168 + test_delivery_unverified_v479 + test_delivery_incomplete_v489 + test_delivery_snapshots_v153` | **49 passed** | 改动边界、scratch 排除、校验过期、交付快照 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 08:11，`logs/pytest-arch02hi-a-2026-11-27.log` |
| 分段全量 M–Z | **3161 passed / 24 skipped** | 09:06，`logs/pytest-arch02hi-b-2026-11-27.log` |
| 合计 | **5164 passed / 24 skipped / 3 deselected** | 与历史全量口径一致 |

## 风险与需要审查的点

- **依赖方向**：`delivery_facts` 依赖 `delivery`、`git_scope`、`validation_facts`，
  无反向依赖，无循环导入。
- **行为逐字保留**：段落识别、计数口径、指纹判据、删除路径解析与返修结构均未改。
- **graph.py 仍很大**：不要据此宣称完整 ARCH-02 拆分完成。
- **全量为分段执行**：两段文件集互补，合计覆盖全部测试文件。

## 建议人工验收

1. 真机跑一条含 shell 新建/删除文件的交付任务，确认「改动：N 个文件」与证据页一致。
2. 全量通过后，再评估写闭合记录或节点/AgentState 的拆分。
