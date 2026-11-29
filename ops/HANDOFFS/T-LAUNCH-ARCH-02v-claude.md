# T-LAUNCH-ARCH-02v 开发交接单

## 任务与范围

- 已实现：审查节点外移。新增 `services/agent/nodes/review.py`（170 行），
  承接 `review_result_node`；`graph.py` 保留同名导入，旧调用路径不变。
  graph.py 3,997 → **3,829 行**。
- 明确未实现：`execute_action`、`create_plan` 节点、`graph_builder` 仍在
  `graph.py`；`_enforce_*` 系列属于收尾节点，留给 ARCH-02w。

## 修改内容

- `services/api/src/blank_api/services/agent/nodes/review.py`：新增，内容与原函数
  逐行一致；依赖全部来自已拆模块（`review.py`、`closure_delivery.py`、
  `parsing.py`、`placeholders.py`、`gates.py`、`usage.py`、`transitions.py`）。
- `services/api/src/blank_api/services/agent/graph.py`：删除函数定义，改为从
  `nodes.review` 导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok True** | `graph.review_result_node` 指向新模块 |
| `pytest` 审查/验收/占位/修复/门禁相关 11 文件 | **162 passed** | 14.20s |
| 全量（与 02w 同批） | 见 ARCH-02w 交接单 | — |

## 风险与需要审查的点

- 审查节点无 graph 局部依赖（`_review_scope_detail`、`_extract_json` 等均在已拆
  模块），抽出后不需要任何兼容 shim。
- 测试中未发现对审查节点内部名字的 monkeypatch；`graph.review_result_node`
  仍可用。

## 建议人工验收

1. 确认 `from blank_api.services.agent.graph import review_result_node` 仍可用。
2. 抽查一个带 done_when 的任务，确认审查事件、修复轮次计数与交付结论不变。
