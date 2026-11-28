# T-LAUNCH-ARCH-08d 开发交接单（SystemDrive/WINDIR 进入子进程环境）

## 任务与范围

继续追查工作区里字面 `%SystemDrive%/ProgramData/Microsoft/Windows/Caches`
目录的来源，并修掉根因。

- 根因（已确认）：
  - 子进程环境 allowlist 只保留了 `SYSTEMROOT`，没有 `SYSTEMDRIVE` / `WINDIR`。
  - Windows 字体缓存/部分 API 读不到 `SystemDrive` 时，把字面
    `%SystemDrive%` 当相对路径，在当前工作区造出缓存目录树。
  - 该目录在任务首个 `list_files` 前就出现，事件流里没有 Agent 工具写。
- 已实现：
  - `shell_env.MINIMAL_KEYS` / `STRICT_KEYS` 加入 `SYSTEMDRIVE`、`WINDIR`。
  - 新增 `test_shell_env_systemdrive_v501.py`。
  - 保留 ARCH-08c 的评测过滤作为旧工作区/异常环境的兜底。

## 修改内容

- `services/api/src/blank_api/services/shell_env.py`：allowlist 补两个 Windows 必需变量。
- 新增 `services/api/tests/test_shell_env_systemdrive_v501.py`。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `test_shell_env_systemdrive_v501 + test_handoff_v12 + test_world_state_v22 + test_sandbox_v07` | **37 passed / 14 skipped** | 环境过滤、快照、沙箱 |
| 星火 daily 复跑（修复后） | **3/3、passRate 100%** | 282,722 tokens（较基线 -58.8%） |
| 新工作区扫描 | **0 个** `%SystemDrive%`/`Caches` 路径 | 最近 3 个 workdir 均无 |
| 全量（排除 3 项 browser 环境红） | **5176 passed / 24 skipped / 3 deselected** | 15:59，`logs/pytest-arch08d-2026-11-28.log` |

## 风险与需要审查的点

- **行为变化**：子进程现在能读到 `SystemDrive`/`WINDIR`；它们是非敏感 Windows
  基础变量，不应影响权限边界。
- **旧工作区**：历史 workdir 里的字面目录仍在；评测过滤（08c）继续兜底。
- **全量已通过**：单次全量 5176 passed。

## 建议人工验收

1. 真机跑一条 daily 任务，确认工作区不再出现 `%SystemDrive%` 目录。
2. 全量通过后，归档本批任务。
