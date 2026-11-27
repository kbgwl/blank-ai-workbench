# T-LAUNCH-ARCH-03a 开发交接单（/run 收敛到队列执行路径）

## 任务与范围

`ARCH-03` 的第一步：`POST /tasks/{id}/run` 不再绕过 `AgentRun` 队列直接调用
`AgentRuntime.run()`，改为与后台 worker 共用「入队 → 认领 → `_execute_claimed_run`」。
对外协议不变：仍是同步请求，仍返回 `{task, evidence}`。

- 已实现：
  - `orchestration/runner.py` 新增 `prepare_inline_run()` 与
    `execute_inline_run()`：前者装配请求、写 `AgentRun`、记 `run.created`；
    后者认领（`claim_run`）、记 `run.started`、执行并返回运行证据。
  - `_execute_claimed_run()` 新增 `reraise=False` 参数并返回 evidence：
    后台 worker 行为不变；同步调用方传 `reraise=True`，原始异常仍交给 HTTP 层
    （保留既有 502 语义）。
  - `api/routes/tasks.py` 的 `run_task()` 改用上述两段；客户端断开仍用
    `asyncio.shield` 保证工作继续。
  - 回归修正：
    - `prepare_inline_run()` 入队前做沙箱档位预检（与运行时同口径），保住
      「档位不可用时整任务拒绝、一步没走」。
    - 同步入口的 `run_request.run_id` 继续使用 `task:<id>:attempt:N`，
      用量账/审批身份/检查点归属不变；run 行 uuid 只用于队列认领与租约。
    - `_record_run_failure()` 同时按 run uuid 与 trace 键查重，避免补写一条
      没有 `terminal.code` 的 `task.failed` 覆盖 runtime 的结构化失败事件。
    - 更新 `test_v163_integration.py`：`/status` 现在能读到同步入口的
      `run_id` 与心跳（旧断言按「/run 不建 run 行」编写，已不符合新架构）。
- 明确未实现：
  - 未删除 `POST /tasks/{id}/run` 路由（对外接口保持不变）。
  - `team.py` 子任务仍走内存 `_BACKGROUND`（ARCH-07 未开始）。
  - `task.dispatch_snapshot` 单一真源尚未完全收口。

## 修改内容

- `services/api/src/blank_api/services/orchestration/runner.py`：
  返回 evidence、`reraise` 开关、新增同步入队/执行函数。
- `services/api/src/blank_api/api/routes/tasks.py`：
  `run_task` 改调用 `prepare_inline_run` + `execute_inline_run`。
- `services/api/tests/test_v163_integration.py`：
  `/status` 断言改为「同步入口也有 run_id 与心跳」。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 导入检查 | **imports_ok** | 路由与 runner 符号一致 |
| `test_agent_v04 + test_agent_boundary_m3_v46 + test_acceptance_retry_v491 + test_empty_response_zero_delivery + test_terminal_code_v430` | **40 passed** | 同步运行、502、审批挂起 |
| `test_stop_failure_hooks_v55 + test_agent_transcript_path_v305 + test_delivery_snapshots_v153 + test_approval_card_v101 + test_scenarios_v153 + test_handoff_e2e_v12 + test_model_switch_v153` | **94 passed** | 审批卡、交付、场景、模型切换 |
| `test_run_lease_v102 + test_approval_async_v193 + test_final_blockers_v112 + test_backend_autostart_v101 + test_ask_goal_skills_v43` | **82 passed** | 租约、审批恢复、自动启动 |
| 4 个回归用例复跑 | **21 passed** | 档位拒绝、run_id 形状、terminal.code、/status |
| 全量分段复跑 A–L | **2003 passed / 3 deselected** | 07:41，`logs/pytest-arch03a-a2-2026-11-27.log` |
| 全量分段复跑 M–Z | **3161 passed / 24 skipped** | 07:48，`logs/pytest-arch03a-b2-2026-11-27.log` |
| 合计 | **5164 passed / 24 skipped / 3 deselected** | 与前次全量口径一致 |

> 分段跑是为规避系统低内存回收；两段文件集互补，合计覆盖全部 392 个测试文件。

## 风险与需要审查的点

- **同步语义变化**：`/run` 现在会留下 `AgentRun` 行并写 `run.created` /
  `run.started` 事件；`/status` 也能读到 run_id 与心跳。依赖「`/run` 不建 run 行」
  的外部脚本需复核。
- **异常路径**：`reraise=True` 只用于同步入口；后台 worker 仍吞异常并记 failed。
- **队列并发**：`/run` 不再经过 `run_manager`，若同一 run 被独立 worker 抢到，
  由 `claim_run` 决定唯一执行者。
- **预检重复**：`_ensure_sandbox_available` 与 `AgentRuntime._prepare` 同一口径但
  代码重复；后续可抽公共函数，降低两处漂移风险。
- **全量为分段执行**：单次全量未在本轮完成（前一次被系统低内存中止），
  合计计数已对齐历史全量。

## 建议人工验收

1. 在内存充足、非提权终端复跑全量（排除 3 项 browser 环境红）。
2. 真机验证：`/run` 同步返回、客户端断开后任务继续、审批挂起与恢复、
   同一任务连续两次 `/run` 的 run 历史（attempt_no 递增）。
3. 确认后，再决定是否真正废弃 `/run` 或继续 ARCH-07。
