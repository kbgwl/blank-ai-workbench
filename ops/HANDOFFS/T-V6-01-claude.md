# T-V6-01 开发交接单（Phase 0 基线 + 完全访问最小放开）

## 任务与范围

- 已实现：
  - Phase 0 基线：版本、CLI、桌面端、前端单测/类型检查/lint/构建、API 健康检查。
  - 完全访问（bypass）下纯装依赖命令自动执行：pip / npm / pnpm / yarn / bun /
    uv / poetry / pipenv；不写 `approved_actions`，不伪造人手批准。
  - 复合命令按最危险动作归类；`pip install … && git push` 等仍逐条确认。
  - 审批矩阵 `DENY` 不再被 bypass 吞掉。
  - 删除、`git push`、部署、数据库迁移、不可逆命令、工作区外写/删仍逐条确认。
  - 同步更新 `AGENTS.md` 内核红线、`docs/agent/services-api.md`、发送栏权限文案。
- 明确未实现：
  - 真实模型 20 次连续工具调用 E2E（当前是网关层 20 次）。
  - 模式快照在全部恢复入口的逐项验证。
  - 工具失败结构化字段、任务/连接状态分维、产物空态、SSE 文案。
  - Windows 运行时能力清单与 `py -3` 自动换解释器。
  - 后端全量回归。

## 修改内容

- `services/api/src/blank_api/services/agent/automation.py`：新增 `classify_actions()`，
  动作签名按危险度排序，补齐 npm/pnpm/yarn/bun/uv/poetry/pipenv 装依赖写法。
- `services/api/src/blank_api/services/permissions.py`：bypass 分支只对“纯装依赖”
  自动放行；保留删除/推送/部署/迁移/不可逆/越界闸门；矩阵 `DENY` 直接返回；
  删除 `_REMEMBERABLE_ACTION_KINDS` 与 `remember_action_kind`；更新模式文案。
- `services/api/src/blank_api/services/agent/nodes/execute.py`：删除动作类型记账
  与 `action_kind_remembered` 事件字段。
- `services/api/tests/test_v165_phase4_modes.py`：旧“装依赖问一次”用例改为自动放行；
  新增复合命令防夹带、矩阵 DENY、剩余高危仍 ASK 的用例。
- `services/api/tests/test_bypass_matrix_v6.py`：新增 v6 §4.7 矩阵；含网关层连续
  20 次普通调用无审批。
- `web/src/components/bot/composer.tsx`、`permission-copy.test.ts`：权限文案与
  新行为同步。
- `AGENTS.md`、`docs/agent/services-api.md`：更新完全访问边界说明。
- `docs/NEXT-DEV-v6-CLAUDE-UPGRADE.md`：记录 Phase 0 / Phase 1 进度。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `node scripts/check_versions.mjs` | 通过 | 0.11.2 一致 |
| `node --test tests/cli.test.mjs` | 通过 | 6 passed |
| `node --test desktop/tests/...` | 通过 | 104 passed |
| `pnpm -C web test` | 通过 | 498 passed |
| `pnpm -C web exec tsc --noEmit` | 通过 | 无输出 |
| `pnpm -C web lint` | 通过 | 0 error / 0 warning |
| `pnpm -C web build` | 通过 | 17/32 页面注入严格 CSP |
| `GET /api/v1/health` | 通过 | 200，database connected |
| 权限/沙箱/审批/子代理 31 文件 | 通过 | 825 passed / 14 skipped |
| `test_bypass_matrix_v6.py` | 通过 | 23 passed（含 20 次网关调用） |
| 后端全量 | 未完成 | 分段跑到 A 组 46% 主动停止；原因：耗时长、可用内存约 2.2GB |

## 风险与需要审查的点

- 完全访问现在会无人工批准执行装依赖；这是用户确认的 v6 口径，但属于权限行为变化。
- `classify_actions` 仍是子串匹配；已把危险动作排在装依赖之前，但新增安装工具写法
  需要补签名，否则会落回普通 bypass 放行（仍不会越过不可逆/越界闸门）。
- 删除 `action_kind_remembered` 事件字段；前端当前未消费，老任务事件不受影响。
- 后端全量未重跑；权限相关 825 条已覆盖主要分支，但仍建议在内存充足时补全量。

## 建议人工验收

1. 重启后端，选择“完全访问”，连续执行 `pip install` / `npm install` 两条命令，
   确认不再出现审批卡，时间线归因为 `mode:bypass`。
2. 执行 `git push`、`rm -rf build`、`alembic migrate`，确认仍各自出现审批卡。
3. 执行 `pip install requests && git push origin main`，确认整条命令仍要审批。
4. 工作区外写/删仍弹 `scope:outside_write`。
