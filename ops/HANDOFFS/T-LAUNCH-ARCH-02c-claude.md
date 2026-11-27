# T-LAUNCH-ARCH-02c 开发交接单（git 审查范围与暂存区判定外移）

## 任务与范围

继续 `ARCH-02`：把审查范围的确定性 git 事实与暂存区路径判定从 `graph.py`
移到独立模块。

- 已实现：
  - 新增 `services/agent/git_scope.py`，容纳 `_in_scratchpad()`、
    `_git_text()`、`_git_path_list()`、`_git_base_sha()`、
    `_scope_relative()`、`_review_git_facts()`、`_short_sha()`、
    `_render_git_scope()`，以及 `_REVIEW_PATHS_SHOWN`、
    `_REVIEW_SCOPE_LIMIT`。
  - `graph.py` 删除这些定义，改为从 `git_scope` 导入；旧路径
    `graph._review_git_facts` / `graph._in_scratchpad` 等仍可用。
  - `runtime.py` 的 `_git_base_sha` 导入路径未改，仍经 graph 再导出。
- 明确未实现：
  - `AgentState`、`AgentSession`、各节点、审批/执行/交付逻辑仍在 graph.py。
  - ARCH-02 的 graph_builder/nodes/gates/recovery 拆分尚未完成。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/git_scope.py`（只读 git 命令
  + 纯路径判定）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除上述 8 个函数与 2 个常量，新增对 `git_scope` 的导入。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import git_scope` | **imports_ok** | 再导出对象同一 |
| `test_review_scope_v427 + test_delivery_changed_paths_v488 + test_agent_v04` | **34 passed** | 范围换算、git 分组、图构造 |
| 图相关 8 文件 | **157 passed** | continuation/plan/delivery/unknown/parity |
| 全量 | 未跑（ARCH-02 系列收口时统一跑） | — |

## 风险与需要审查的点

- **`_in_scratchpad` 位置变化**：它从 graph 移到 git_scope，graph 以同名导入
  再导出；调用方与测试路径不变。若后续有模块直接依赖 `graph._in_scratchpad`，
  可逐步改为导入 `git_scope`。
- **行为逐字保留**：git 命令、超时、路径前缀换算、排除目录与渲染文案均未改。
- **graph.py 仍很大**：不要据此宣称 ARCH-02 完成。
- **全量未跑**：ARCH-02 系列收口时必须跑全量。

## 建议人工验收

1. 在一个 git 工作区跑一次交付审查，确认「确定性范围」的 base/head、
   四组路径与排除 `.blank/` 的行为不变。
2. 全量通过后，继续抽 claim 校验或评估节点/AgentState 拆分。
