# T-LAUNCH-ARCH-08a 开发交接单（Prompt 分层与日常工具视图）

## 任务与范围

`ARCH-08`（Prompt 三层按需加载）的第一步：确认现有分层、给出日常场景的
lean 工具视图，并记录真实模型基线的可用性。

- 已实现：
  - `tool_profile(tier, *, daily=False)`：日常场景返回 `PROFILE_LEAN`；
    其余场景维持原逻辑（LIGHT → lean，其他 → full）。
  - `AgentSession._scope_tools()` 传入当前场景；仅当 `tiered_tools` 开关
    开启时生效（默认关闭，默认行为不变）。
  - 新增 `tests/test_prompt_layers_v499.py`：日常/编程提示分层、静态提示
    字节稳定、工具视图判据。
- 明确未实现：
  - 没有改默认 `tiered_tools` 开关；日常 lean 视图默认不生效。
  - 没有裁剪 `CODING_INSTRUCTIONS` 或工具 schema 描述文本。
  - 没有完成“改动后 token/通过率”对照（见下）。

## 真实模型基线（2026-11-28）

| Provider | 任务数 | 通过 | 总 tokens | 平均 tokens | 备注 |
|---|---|---|---|---|---|
| GLM-4.5-flash | 3 | 0/3 | 53,735 | 17,912 | 每题 1 次调用即结束，未产出交付 |
| mistral-large | 3 | 0/3 | 0 | 0 | 供应商无有效返回，基线不可用 |

结论：当前可用真实模型在 daily 三题上通过率为 0，不能作为“改动后是否退化”
的对照；mistral 调用不可用。因此本次不把 lean 视图设为默认，避免无可验证的
质量回归。

## 修改内容

- `services/api/src/blank_api/services/agent/graph.py`：`tool_profile` 增加
  `daily` 分支；`_scope_tools` 读取场景。
- 新增 `services/api/tests/test_prompt_layers_v499.py`。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `test_prompt_layers_v499 + test_output_styles_v47 + test_anti_ai_output_v190 + test_scenarios_v153` | **51 passed** | 分层、哈希、场景、工具视图 |
| `test_agent_v04 + test_agent_continuation_v25 + test_plan_workflow_v397 + test_tool_budget_v427 + test_command_tool_restrictions_v310 + test_scenarios_v153` | **90 passed** | graph/工具视图/场景回归 |
| daily 真实基线（GLM） | **0/3 通过，53,735 tokens** | `evals/benchmarks/daily/report-baseline-arch08a.json` |
| daily 真实基线（mistral） | **不可用（0 tokens）** | `...report-baseline-mistral-arch08a.json` |
| 全量 | 未跑（默认行为不变） | — |

## 风险与需要审查的点

- **默认不生效**：`tiered_tools` 关闭时 `_scope_tools` 直接返回，日常 lean
  视图不会改变当前产品行为。
- **能力可发现**：lean 隐藏的工具仍可通过 `tool_search` 激活；但日常任务若
  依赖未激活工具，可能多一步检索。
- **评测缺口**：没有可用质量基线，不能宣称 token 降幅与通过率双赢。
- **全量未复跑**：当时可用内存约 1.7GB，未再次跑全量；默认行为不变，定向
  141 项通过。需在内存充足时补一次全量。
- **建议**：换用更强的 provider 跑同一 daily 三题基线后，再决定是否默认开启
  `tiered_tools` 或进一步裁剪提示。

## 建议人工验收

1. 在设置里开启 `tiered_tools`，跑一条日常任务，确认工具表变短且
   `tool_search` 仍能拉回所需工具。
2. 用更强模型重跑 daily 三题，记录 token 与通过率后，再决定是否默认启用。
3. 全量通过后，再评估是否进入 `CODING_INSTRUCTIONS` 裁剪。
