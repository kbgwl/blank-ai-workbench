# T-LAUNCH-ARCH-04 开发交接单（AgentRun 1:N，保留每次执行历史）

## 任务与范围

按 `docs/MASTER-LAUNCH-PLAN.md` 的 `ARCH-04`：把 `AgentRun` 从
`task_id` 唯一（重试覆盖旧行）改为 `(task_id, attempt_no)`，保留每次执行。

- 已实现：
  - `AgentRun` 新增 `attempt_no`（从 1 开始，`server_default="1"`）；
    唯一约束从 `uq_agent_runs_task_id` 改为
    `uq_agent_runs_task_attempt (task_id, attempt_no)`。
  - 新增 Alembic `0038_agent_run_attempts`：SQLite 用
    `batch_alter_table(recreate="always")` 重建，MySQL/PG 走
    `add_column/drop_constraint/create_unique_constraint`。
  - `queue.latest_run()`：按 `attempt_no` 取最新执行；`enqueue_run()` 在
    上一次已终态时新建 `attempt_no + 1` 的行，不再覆盖。并发撞唯一约束时
    用 savepoint 转成 409 `task_running`。
  - 路由与编排层所有“按 task 取单条 run”的查询改用 `latest_run()`：
    `GET /tasks/{id}/run`（响应新增 `attempt_no`）、审批恢复、审批后入队
    竞争检查、恢复/重试入参、暂停、任务状态。
- 明确未实现：
  - 前端 run 历史列表（目前只取最新一次；历史行已保留，接口可后续补）。
  - 旧 run 的归档/清理策略（当前不自动删除，历史会持续增长）。
  - ARCH-02/03/07。

## 修改内容

- `services/api/src/blank_api/models/run.py`：`attempt_no` + 新唯一约束。
- `services/api/alembic/versions/0038_agent_run_attempts.py`：新增迁移。
- `services/api/src/blank_api/services/agent/queue.py`：
  `latest_run()`；`enqueue_run()` 新建 attempt + savepoint 冲突处理。
- `services/api/src/blank_api/api/routes/tasks.py`：
  改用 `latest_run()`；`get_task_run` 返回 `attempt_no`。
- `services/api/src/blank_api/services/orchestration/runner.py`：
  审批恢复的 existing_run 改用 `latest_run()`。
- `services/api/tests/test_final_blockers_v112.py`：
  `test_a_task_never_owns_two_runs` 改为
  `test_a_task_keeps_one_active_run_and_keeps_history`，断言 active 仍 409、
  终态后新行 `attempt_no=2`、旧行保留。
- `services/api/tests/test_approval_async_v193.py`：`_run_row` 取最新 run。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 临时 SQLite `alembic upgrade head` | **成功** | 表结构出现 `attempt_no` 与新唯一约束 |
| `alembic downgrade base` → `upgrade head` | **成功** | 迁移往返 |
| `test_schema_agreement_v29` | **通过** | alembic 与 create_all schema 一致 |
| 定向（最终 blockers/worker/租约/审批/触发器/v163） | **63 passed** | 历史、active guard、审批恢复 |
| 定向（enqueue savepoint 后） | **35 passed** | queue/worker/租约/审批 |
| 全量（排除 3 项 browser 环境红） | **5164 passed / 0 failed / 24 skipped / 3 deselected** | 16:39，`logs/pytest-arch04-2026-11-27.log` |

## 风险与需要审查的点

- **MySQL/PG 迁移路径**：本机只实测了 SQLite；非 SQLite 分支走普通
  `drop_constraint/create_unique_constraint`，需要真 MySQL/PG 跑一次。
- **历史增长**：每次重试/恢复都会新增一行，当前没有归档/清理策略；
  长期使用需要按任务或用量的保留策略。
- **并发入队**：savepoint 处理了唯一约束冲突，但两个请求同时读到同一
  latest 时，其中一个会 409；调用方应把它当作“已有人在排”处理。
- **API 形状**：`GET /tasks/{id}/run` 只返回最新一次并新增 `attempt_no`；
  需要历史列表的界面要另开接口，不能假设这个接口返回全部。
- **旧数据**：迁移把已有行统一填 `attempt_no=1`；旧库一任务一行，符合预期。
- **前端**：当前界面不展示 attempt_no；如果要显示“第几次执行”，需要补 UI。

## 建议人工验收

1. 真机创建任务 → 失败/取消 → 重试，确认数据库出现两条 `agent_runs`，
   `attempt_no` 分别为 1/2，旧行仍在。
2. 真机连点两次「开始」，确认第二次 409，不会出现两条 queued。
3. 审批通过后恢复，确认新 run 的 `attempt_no` 递增，审批决定仍只投递一次。
4. 在 MySQL/PG 上跑一次 `alembic upgrade head` 与 schema 对账。
5. 全量通过后，再进入 ARCH-02（拆 graph.py）或 ARCH-03/07。
