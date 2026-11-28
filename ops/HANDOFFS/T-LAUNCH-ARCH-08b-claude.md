# T-LAUNCH-ARCH-08b 开发交接单（未展开环境变量路径护栏）

## 任务与范围

修复星火 daily 评测里暴露的文件纪律问题：Agent 把 `%SystemDrive%` 当成真实
路径，在工作区里造出字面 `%SystemDrive%/ProgramData/...` 目录树。

- 已实现：
  - `services/tools/paths.py` 的 `resolve_for_write()` 拒绝包含
    `%VAR%` 形式的路径，返回 422 `path_unexpanded_env`，并在消息里指路：
    用真实路径，或交给 `run_shell` 由 cmd 展开。
  - 只拦文件工具的写入路径；shell 命令不受影响。
- 明确未实现：
  - 不拦读取路径（读取不会创建目录）。
  - 不改变 `run_shell` 的 cmd 展开行为。

## 修改内容

- `services/api/src/blank_api/services/tools/paths.py`：新增正则与写入前检查。
- 新增 `services/api/tests/test_unexpanded_env_path_v500.py`：3 条判据。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `test_unexpanded_env_path_v500 + test_fs_broker_v93 + test_workspace_scope_v191` | **28 passed** | 护栏、broker、工作区边界 |
| 全量（排除 3 项 browser 环境红） | **5175 passed / 24 skipped / 3 deselected** | 16:00，`logs/pytest-arch08b-2026-11-28.log` |
| 星火 daily 复跑（护栏后） | **3/3 解出、244,514 tokens；`passRate` 仍 0%** | `report-arch08b-guard-spark.json` |

## 风险与需要审查的点

- **合法文件名**：只有成对 `%NAME%` 才会被拦；`100%done.txt` 仍可用。
- **仅文件工具**：`run_shell` 的 `%VAR%` 仍由 cmd 展开，不会误伤。
- **错误码**：新增 `path_unexpanded_env`，前端若统一渲染错误需识别。
- **未解决评测里的字面目录**：护栏后星火复跑仍出现
  `%SystemDrive%/ProgramData/Microsoft/Windows/Caches/*.db`；事件流里没有
  对应的文件工具写或 `run_shell` 命令，来源更像 Windows 字体缓存/沙箱环境
  在 cwd 下落盘，而不是 Agent 的文件工具。`passRate` 仍为 0%；需要单独排查
  SnapshotStore/沙箱环境，不能据此认为本护栏无效（它仍防文件工具直接写这种路径）。
- **全量已通过**：单次全量 5175 passed。

## 建议人工验收

1. 用 write_file 写 `%SystemDrive%/x.txt`，确认 422 且不创建目录。
2. 用 run_shell 执行 `echo %SystemDrive%`，确认仍正常展开。
3. 全量通过后，重跑星火 daily 观察 `passRate` 是否不再被该目录拉低。
