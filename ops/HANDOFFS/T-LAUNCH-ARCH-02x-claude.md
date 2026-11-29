# T-LAUNCH-ARCH-02x 开发交接单

## 任务与范围

- 已实现：计划节点外移。新增 `services/agent/nodes/plan.py`（约 330 行），承接
  `create_plan_node`；`READONLY_TOOLS` 常量从 `graph.py` 移到
  `services/agent/directives.py`（只读工具白名单本就属于指令边界）。
  graph.py 3,322 → **2,978 行**，保留 `create_plan_node` / `READONLY_TOOLS`
  同名导入，旧调用路径不变。
- 明确未实现：`execute_action_node` 及其执行辅助、`graph_builder` 仍在
  `graph.py`；`_stop_hook_gate` 等 Stop 钩子函数仍在原文件。

## 修改内容

- `services/api/src/blank_api/services/agent/directives.py`：新增 `READONLY_TOOLS`
  常量及原注释。
- `services/api/src/blank_api/services/agent/nodes/plan.py`：新增，函数体与原实现
  逐行一致；依赖全部来自已拆模块（intent/parsing/planner/scenarios/session 等）。
- `services/api/src/blank_api/services/agent/graph.py`：删除 `READONLY_TOOLS`
  定义与 `create_plan_node`，改为导入；`nodes.plan` 导入紧邻其他节点导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok True True** | `graph.create_plan_node`、`graph.READONLY_TOOLS` 均指向新位置 |
| `pytest` 计划/意图/指令/只读/场景/预算/监督者相关 14 文件 | **227 passed** | 30.82s |
| 全量（排除 3 项 browser 环境红） | **5176 passed / 24 skipped / 3 deselected** | 16:37，`logs/pytest-arch02x-2026-11-29.log` |

## 风险与需要审查的点

- `READONLY_TOOLS` 被 `graph.py` 的 pre-tool 钩子与执行段继续使用；改为从
  `directives` 导入后仍是同一个 frozenset 对象，测试里的 `graph.READONLY_TOOLS`
  断言不受影响。
- `create_plan_node` 内部的 `from ...supervisor import execution_override` 保持
  函数内局部导入，避免启动期循环依赖。
- 旧注释“模型返回既没有正文也没有工具调用…”仍留在 graph.py，原本就与
  `EMPTY_RESPONSE_NUDGE` 外移后脱节，属于既有问题，本卡不顺手改。

## 建议人工验收

1. 确认 `from blank_api.services.agent.graph import create_plan_node, READONLY_TOOLS`
   仍可用。
2. 抽查一次只读指令任务与一次普通动作任务，确认意图判定、快照时机、步数上限
   与拆分前一致。
