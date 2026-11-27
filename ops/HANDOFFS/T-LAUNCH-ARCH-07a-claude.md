# T-LAUNCH-ARCH-07a 开发交接单（团队发言入库与统一执行）

## 任务与范围

`ARCH-07` 的第一步：团队每次 Bot 发言不再只建内存任务并直接调
`AgentRuntime.run()`，而是同时落一条 `AgentRun`，并走与普通任务相同的
「认领 → `_execute_claimed_run`」执行路径。

- 已实现：
  - `services/team.py` 的 `_run_turn()` 在创建 Task/TeamMessage 后调用
    `enqueue_run()` 写一条 `AgentRun`，payload 标记
    `origin="team"` 并记录 group/round/message/bot 与 provider。
  - 执行改为 `execute_inline_run(run.id, worker_id, request)`：
    先 `claim_run`，再与 worker 共用 `_execute_claimed_run`，返回 evidence。
  - 团队轮的 `request.run_id` 仍保留 `team-<round>-<message>` 可读键，
    用量账与事件归属不变。
  - `recover_pending_runs()` 对 `origin="team"` 的 run **明确判死并留下原因**，
    避免进程重启后在没有群协议/成员上下文的情况下静默重跑成普通任务。
- 明确未实现：
  - 团队轮的**重启恢复**：群协议、transcript、成员上下文尚未入库到可重建
    RunRequest 的程度，因此重启后本轮会失败并要求重新发起，而不是自动续跑。
  - 团队进度汇总未改成基于 AgentRun 的聚合口径。
  - 轮内审批恢复仍走原 `resume` 路径。

## 修改内容

- `services/api/src/blank_api/services/team.py`：
  run 入库、统一执行入口、局部导入避免循环。
- `services/api/src/blank_api/services/orchestration/runner.py`：
  恢复扫描时对 team-origin run 判死并写原因。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `import team` / `import api.routes` | **ok** | 无新增循环导入 |
| `test_team + test_team_edges_v139 + test_team_midround_v141 + test_team_queue_v140` | **23 passed** | 群聊轮次、边界、中途插话、队列 |
| 受影响 B 段 M–Z | **3161 passed / 24 skipped** | 10:01，`logs/pytest-arch07a-b-2026-11-27.log` |
| A 段 A–L | 沿用 02j 全绿 **2003 passed** | 本切片未改 A 段覆盖的模块 |

> 团队轮的重启恢复未实现：现有产品语义是「服务重启 → 本轮中断，请重新发送」
> （`recover_interrupted_rounds`），与本卡的「明确判死」一致。

## 风险与需要审查的点

- **恢复语义**：团队轮在重启后会被判 failed，而不是自动续跑。这是有意的
  安全选择，但还没有达到 ARCH-07 的「持久化恢复」目标。
- **payload 体积**：只存标识符，不存 transcript；恢复需要另建重建函数。
- **循环导入**：team 对 runner 使用局部导入，避免 routes → runner → projects
  的既有环。
- **恢复语义与产品一致**：`recover_interrupted_rounds` 原本就把重启中断的轮次
  判 failed；本卡只是让对应的 AgentRun 也明确判死，没有改变用户可见行为。

## 建议人工验收

1. 真机发起一轮群聊，确认每个 Bot 发言都有一条 `agent_runs` 记录与
   `run.created`/`run.started` 事件。
2. 在团队轮进行中重启后端，确认本轮明确失败并提示重新发起，而不是静默重跑。
3. 全量通过后，再决定是否实现团队轮的重建恢复（ARCH-07b）。
