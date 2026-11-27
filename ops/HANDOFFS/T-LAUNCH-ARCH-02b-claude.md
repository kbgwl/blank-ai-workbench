# T-LAUNCH-ARCH-02b 开发交接单（系统提示常量与组装外移）

## 任务与范围

继续 `ARCH-02`：把系统提示常量与组装函数从 `graph.py` 移到独立模块。

- 已实现：
  - 新增 `services/agent/prompts.py`，容纳 `_SYSTEM_HEAD`、
    `CODING_INSTRUCTIONS`、`_SYSTEM_TAIL`、`SYSTEM_PROMPT`、`STYLE_PROMPT`、
    `DAILY_PROMPT`、`compose_system_prompt_parts()`、
    `compose_system_prompt_parts_sizes()`、`compose_system_prompt()`。
  - `graph.py` 删除这些定义，改为从 `prompts` 导入；旧路径
    `graph.SYSTEM_PROMPT` / `graph.compose_system_prompt` 仍可用。
- 明确未实现：
  - `AgentState`、`AgentSession`、各节点、审批/执行/交付逻辑仍在 graph.py。
  - ARCH-02 的 graph_builder/nodes/gates/recovery 拆分尚未完成。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/prompts.py`（纯字符串 + 纯函数）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除提示词常量与组装函数，新增对 `prompts` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import prompts` | **imports_ok** | 无循环导入 |
| `test_output_styles_v47 + test_agent_v04 + test_scenarios_v153 + test_token_trimming` | **69 passed** | 提示词哈希/场景/裁剪 |
| 图相关 8 文件 | **122 passed** | continuation/plan/delivery/unknown/parity |
| 全量 | 未跑（ARCH-02 系列收口时统一跑） | — |

## 风险与需要审查的点

- **逐字节一致**：`test_output_styles_v47` 的系统提示哈希通过，说明移动没有
  改变拼接结果；后续改提示词仍需同步哈希。
- **旧导入路径**：graph.py 以同名导入再导出；新代码可逐步直接导入 `prompts`。
- **graph.py 仍很大**：不要据此宣称 ARCH-02 完成。
- **全量未跑**：ARCH-02 系列收口时必须跑全量。

## 建议人工验收

1. 真机切一次输出样式/日常场景，确认系统提示分段与行为不变。
2. 全量通过后，继续抽 git 审查范围或交付 claim 校验等纯逻辑。
