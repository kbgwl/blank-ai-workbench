# T-LAUNCH-ARCH-02a 开发交接单（graph.py 第一批纯函数外移）

## 任务与范围

开始 `ARCH-02`：先把不依赖图状态的解析/收尾取文函数从 `graph.py` 移出。

- 已实现：
  - 新增 `services/agent/parsing.py`，容纳 `_PLAN_MARKER`、`_parse_plan()`、
    `_plan_is_really_answer()`、`_extract_json()`、`_last_assistant_text()`、
    `_first_answer_text()`。
  - `graph.py` 删除这些定义，改为从 `parsing` 导入；旧路径
    `graph._parse_plan` 等仍可用，测试无需改。
- 明确未实现：
  - `graph.py` 仍约 8.7k 行；系统提示常量与 `compose_system_prompt*`、
    `AgentState`/`AgentSession`、各节点仍在原文件。
  - ARCH-02 的最终目标（拆成 graph_builder/nodes/gates/recovery/prompts）
    尚未完成；本卡只是第一刀。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/parsing.py`。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除上述 6 个符号定义；新增对 `parsing` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import parsing` | **imports_ok** | 无循环导入 |
| `test_db_pool_resilience + test_agent_v04 + test_token_trimming + test_output_styles_v47` | **63 passed** | 解析、答案判定、样式 |
| 图相关 8 文件（continuation/scenarios/plan/delivery/unknown/claude parity） | **122 passed** | 图主路径 |
| 全量 | 未跑（ARCH-02 系列收口时统一跑） | — |

## 风险与需要审查的点

- **纯函数边界**：这六个函数不读图状态、不写库；如果后续有人给它们加
  运行时依赖，应改放到更合适的模块，而不是继续堆在 parsing.py。
- **符号再导出**：`graph.py` 仍以同名导入暴露这些函数；现有测试与调用方不变，
  新代码应逐步直接导入 `parsing`。
- **graph.py 仍然很大**：不要据此宣称 ARCH-02 完成。
- **全量未跑**：本轮 185 项定向通过；ARCH-02 系列收口时必须跑全量。

## 建议人工验收

1. 真机跑一条“计划被误判为回答”的任务，确认仍直接给答案而不是空转一轮。
2. 全量通过后，继续抽系统提示组装或 git 审查范围等纯逻辑段落。
