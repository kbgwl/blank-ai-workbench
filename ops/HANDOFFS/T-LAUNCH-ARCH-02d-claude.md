# T-LAUNCH-ARCH-02d 开发交接单（校验事实与虚假声称剥离外移）

## 任务与范围

继续 `ARCH-02`：把「测试没过时正文不许声称已验证」的判据从 `graph.py`
移到独立模块。

- 已实现：
  - 新增 `services/agent/claims.py`，容纳 `_VERIFY_CLAIM_RE`、
    `_validation_fact()`、`_strip_verify_claims()`、
    `_enforce_validation_claim()`。
  - `graph.py` 删除这些定义，改为从 `claims` 导入；旧路径
    `graph._validation_fact` / `graph._strip_verify_claims` /
    `graph._VERIFY_CLAIM_RE` 等仍可用。
  - `_enforce_no_false_claim()` 保留在 graph.py，仍按「先校验声称、再动作声称」
    的顺序组合；动作侧（`_ACTION_CLAIM` / `_acted_successfully`）未动，
    以免影响 `mutation_battery_authorization_v417.py` 的变异锚点。
- 明确未实现：
  - 动作声称对账（`_enforce_action_claim`）仍在 graph.py。
  - `AgentState`、`AgentSession`、各节点仍在 graph.py。

## 修改内容

- 新增 `services/api/src/blank_api/services/agent/claims.py`（纯字符串/字典判定）。
- `services/api/src/blank_api/services/agent/graph.py`：
  删除 4 个符号定义，新增对 `claims` 的导入；`_enforce_no_false_claim` 保留。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import graph` / `import claims` | **imports_ok** | 再导出对象同一 |
| `test_legacy_fixes_v162 + test_validation_gate + test_no_false_action_claim_v416 + test_delivery_unverified_v479` | **75 passed** | 声称剥离、失败披露、动作对账 |
| 全量 | 未跑（ARCH-02 系列收口时统一跑） | — |

## 风险与需要审查的点

- **类型注解**：新模块用 `Any` 代替 `AgentState`，避免与 graph 循环导入；
  运行时行为不变（只调用 `.get()`）。
- **行为逐字保留**：正则、披露文案、状态短路顺序均未改。
- **动作声称仍留在 graph**：变异电池第 6 条锚定 graph.py，未改测试。
- **graph.py 仍很大**：不要据此宣称 ARCH-02 完成。
- **全量未跑**：ARCH-02 系列收口时必须跑全量。

## 建议人工验收

1. 真机跑一条测试失败的任务，确认交付正文仍剥离「已验证」并附失败披露。
2. 全量通过后，再评估动作声称对账与节点/AgentState 的拆分。
