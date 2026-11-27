# T-LAUNCH-ARCH-07b 开发交接单（团队轮重启自动续跑）

## 任务与范围

按用户确认的产品语义变更：团队轮不再「重启即中断，请重新发送」，而是从
`AgentRun.request_payload` 重建当轮请求，跑完后收尾并继续推进本轮。

- 已实现：
  - `services/team.py`
    - 入队时把当轮 `goal/title/system_instructions/max_steps/permission_mode/
      sandbox_tier/thread_ref/team_scope/memory_source/run_id/origin_run_id`
      一并写进 `AgentRun.request_payload`。
    - `recover_interrupted_rounds()` 跳过「有 queued/running AgentRun」的轮次，
      只中断没有 run 可恢复的孤儿轮次。
    - 新增 `finalize_recovered_team_turn(run_id, evidence=None)`：恢复执行结束后
      写回 `TeamMessage`、累计 tokens、跑 TeammateIdle 钩子，并在本轮仍为
      running 时用新的编排器继续推进队列。
  - `services/orchestration/runner.py`
    - 新增 `_team_run_request()`：从 payload 重建 `RunRequest`（不再回查群聊）。
    - `recover_pending_runs()` 对 team-origin run 走重建 → 认领 → 执行 →
       `finalize_recovered_team_turn()`，不再判死。
  - `worker.py`
    - `_request_for()` 识别 team-origin payload 并走同一重建函数；
    - 执行后若 `request.team_scope` 非空，调用团队收尾并续推。
- 明确未实现：
  - 团队轮内审批恢复仍走原 `resume` 路径（未改）。
  - 进度汇总仍按 TeamRound.tokens，而不是 AgentRun 聚合查询。
  - `_finalize_turn` 仍是实例方法，恢复路径临时新建 `TeamOrchestrator()`。

## 修改内容

- `services/api/src/blank_api/services/team.py`：payload 快照、恢复扫描跳过、
  恢复收尾函数。
- `services/api/src/blank_api/services/orchestration/runner.py`：团队请求重建与
  恢复执行链。
- `services/api/src/blank_api/worker.py`：独立 worker 的团队请求重建与收尾。
- 新增 `services/api/tests/test_team_resume_v497.py`：两条恢复扫描判据。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok** | team/worker 均可导入 |
| `test_team_resume_v497` | **2 passed** | 有在途 run 不判死；孤儿轮仍中断 |
| 团队/恢复/租约/审批 8 文件 | **49 passed** | 团队轮、worker 恢复、租约、审批 |
| 分段全量 A–L | **2003 passed / 3 deselected** | 10:05，`logs/pytest-arch07b-a-2026-11-27.log` |
| 分段全量 M–Z | **3163 passed / 24 skipped** | 11:14，`logs/pytest-arch07b-b-2026-11-27.log` |
| 合计 | **5166 passed / 24 skipped / 3 deselected** | 含新增 2 条恢复扫描判据 |

## 风险与需要审查的点

- **语义变更**：服务重启后团队轮会自动继续，不再是「请重新发送」；这是用户
  明确确认的方向。
- **模型客户端**：`_team_run_request` 用 `build_adapter(provider, None)` 重建；
  生产环境走默认 httpx 客户端，测试环境注入的 mock transport 不适用于恢复路径。
- **收尾幂等**：`finalize_recovered_team_turn` 只在 `TeamMessage.status ==
  "running"` 时执行，避免与进程内路径重复收尾。
- **多进程**：独立 worker 也会重建并收尾；仍需真机验证 worker 与恢复扫描不会
  同时抢同一条 run（`claim_run` 是唯一裁决）。
- **全量为分段执行**：两段文件集互补，合计覆盖全部测试文件。

## 建议人工验收

1. 在团队轮执行中重启后端，确认本轮自动续跑、消息与 tokens 正确。
2. 用独立 worker 形态重启，确认 worker 接管并继续推进。
3. 全量通过后，再处理进度汇总或废弃 `/run`。
