# T-LAUNCH-ARCH-08a 开发交接单（Prompt 分层与日常工具视图）

## 任务与范围

`ARCH-08`（Prompt 三层按需加载）的第一步：确认现有分层、给出日常场景的
lean 工具视图，并记录真实模型基线的可用性。

- 已实现：
  - `tool_profile(tier, *, daily=False)`：日常场景返回 `PROFILE_LEAN`；
    其余场景维持原逻辑（LIGHT → lean，其他 → full）。
  - `AgentSession._scope_tools()` 传入当前场景；**日常场景不再等
    `tiered_tools` 开关**，默认走 lean；其他场景仍受该开关保护。
  - 新增 `tests/test_prompt_layers_v499.py`：日常/编程提示分层、静态提示
    字节稳定、工具视图判据。
- 明确未实现：
  - 没有裁剪 `CODING_INSTRUCTIONS` 或工具 schema 描述文本。
  - 默认设置下的最终复跑已完成（3/3，253,941 tokens）。

## 真实模型基线（2026-11-28，讯飞星火）

### 先修评测环境

8060 评测后端是 **2026-11-15 启动的旧进程**，事件流里仍是
`scenario.refused / readonly_scenario`（旧「日常只读」逻辑），所以 GLM、
mistral、星火的早期 daily 结果全部 0/3 无效。已按原环境重启：

```
BLANK_DATABASE_URL=sqlite+aiosqlite:///E:/tmp/bench323/bench.db
BLANK_SECRET_KEY_FILE=E:/tmp/bench323/secret.key
BLANK_SANDBOX_ENABLED=0  PYTHONPATH=src
```

评测库 `bench.db` 缺少迁移 0038（`agent_runs.attempt_no`），已执行
`alembic upgrade head` 补到 0038。

### 对照结果（daily-001/002/003）

| 运行 | 工具视图 | 解出 | 测试通过 | 总 tokens | 平均 tokens | 备注 |
|---|---|---|---|---|---|---|
| 当前代码基线 | full（`tiered_tools` 关） | **3/3** | 100% | 686,764 | 228,921 | `report-current-spark-arch08a.json` |
| lean 对照 | lean（`tiered_tools=1`） | **3/3** | 100% | **307,065** | **102,355** | `report-arch08a-lean-spark.json`；**-55.3%** |
| 默认设置复跑 | 日常默认 lean | **3/3** | 100% | **253,941** | **84,647** | `report-arch08a-default-spark.json`；**-63.0%** |

说明：评测报告的 `passRate` 仍显示 0%，原因不是 harness 误报：评测工作区里
确实出现了一个**字面名为 `%SystemDrive%` 的目录**（下面还有
`ProgramData/Microsoft/Windows/Caches/*.db`），是 Agent 把未展开的环境变量
当成了路径。它违反「只允许改 expectedFiles」的文件纪律，因此
`noUnexpectedChanges=false`；`solved/pass@1` 与 `testPassRate` 仍为 100%。
这是 Agent 的文件纪律问题，不是模型能力或 harness 计数错误。

## 修改内容

- `services/api/src/blank_api/services/agent/graph.py`：`tool_profile` 增加
  `daily` 分支；`_scope_tools` 读取场景。
- 新增 `services/api/tests/test_prompt_layers_v499.py`。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `test_prompt_layers_v499 + test_output_styles_v47 + test_anti_ai_output_v190 + test_scenarios_v153` | **51 passed** | 分层、哈希、场景、工具视图 |
| `test_agent_v04 + test_agent_continuation_v25 + test_plan_workflow_v397 + test_tool_budget_v427 + test_command_tool_restrictions_v310 + test_scenarios_v153` | **90 passed** | graph/工具视图/场景回归 |
| 星火 daily 当前代码基线 | **3/3 解出，686,764 tokens** | `report-current-spark-arch08a.json` |
| 星火 daily lean 对照 | **3/3 解出，307,065 tokens（-55.3%）** | `report-arch08a-lean-spark.json` |
| 默认设置星火复跑 | **3/3 解出，253,941 tokens（-63.0%）** | `report-arch08a-default-spark.json` |
| 默认生效后定向复跑 | **35 passed** | 工具视图/场景/agent |
| daily/scenario 筛选 | **44 passed** | 日常与场景相关用例 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 13:09，`logs/pytest-arch08a-a-2026-11-28.log` |
| 分段全量 M–Z | **3169 passed / 24 skipped** | 17:33，`logs/pytest-arch08a-b-2026-11-28.log` |
| 合计 | **5172 passed / 24 skipped / 3 deselected** | 全量绿 |

## 风险与需要审查的点

- **默认行为变更**：日常场景现在默认 lean；其他场景仍由 `tiered_tools` 控制。
  星火 daily 三题 3/3、测试 100%，token 从 686,764 降到 253,941（-63.0%）。
- **能力可发现**：lean 隐藏的工具仍可通过 `tool_search` 激活；但日常任务若
  依赖未激活工具，可能多一步检索。
- **文件纪律失败**：工作区出现字面 `%SystemDrive%` 目录，Agent 把未展开的
  环境变量当路径；`passRate` 因此为 0%，以 `solved/pass@1` 与
  `testPassRate` 为准。可在提示层增加「不要用未展开的环境变量做路径」护栏。
- **全量已通过**：分段合计 **5172 passed / 24 skipped / 3 deselected**。
- **建议**：换用更强的 provider 跑同一 daily 三题基线后，再决定是否默认开启
  `tiered_tools` 或进一步裁剪提示。

## 建议人工验收

1. 在设置里开启 `tiered_tools`，跑一条日常任务，确认工具表变短且
   `tool_search` 仍能拉回所需工具。
2. 用更强模型重跑 daily 三题，记录 token 与通过率后，再决定是否默认启用。
3. 全量通过后，再评估是否进入 `CODING_INSTRUCTIONS` 裁剪。
