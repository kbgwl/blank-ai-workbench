# T-LAUNCH-ARCH-02 系列收口交接单

## 任务与范围

`ARCH-02` 的第一阶段收口：把 graph.py 中可独立、无图状态依赖的逻辑切成模块。

- 已完成（a–e）：
  - `parsing.py`：计划/JSON/收尾取文。
  - `prompts.py`：系统提示常量与组装（逐字节一致）。
  - `git_scope.py`：暂存区判定、git 只读命令、审查范围四组路径与渲染。
  - `claims.py`：校验声称正则、失败披露、虚假声称剥离。
  - `validation_facts.py`：改动计数/指纹、自测命令识别、跳过校验构造。
  - `graph.py` 对以上符号全部保留同名导入，旧调用路径不变。
- 明确未做：
  - 计划中的 `agent/nodes/`、`agent/graph_builder.py`、`agent/gates.py`、
    `agent/recovery.py` 深度拆分。
  - `AgentState`、`AgentSession` 及其方法仍在 graph.py。
  - 动作声称对账（`_enforce_action_claim`）留在 graph.py，未动变异电池锚点。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 全量（排除 3 项 browser 环境红） | **5164 passed / 24 skipped / 3 deselected** | 28:02，`logs/pytest-arch02e-2026-11-27.log` |

3 项排除为 `test_browser_check_v427.py` 中依赖真实 Chrome 的提权临时目录环境红，
非本次改动引入；进程残留已在此前修复。

## 风险与需要审查的点

- **graph.py 仍然很大**：本系列只做了低风险纯逻辑外移，未达到计划中的完整拆分。
- **再导出依赖**：若后续直接删除 graph 的同名导入，需先全仓搜索调用方。
- **未在非提权终端复跑**：3 项 browser 环境红仍需非提权终端确认。

## 建议人工验收

1. 真机跑一条交付任务，确认审查范围、校验披露与交付文本不变。
2. 人工验收 a–e 各交接单后，再决定是否投入节点/AgentState 深度拆分。
