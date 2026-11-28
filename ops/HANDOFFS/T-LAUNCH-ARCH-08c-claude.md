# T-LAUNCH-ARCH-08c 开发交接单（评测脚本同步系统缓存口径）

## 任务与范围

排查星火 daily 报告里 `%SystemDrive%/ProgramData/Microsoft/Windows/Caches/*.db`
被算成误改、导致 `passRate=0%` 的问题。

- 已实现：
  - 确认该目录在任务开始前就已存在：任务首个 `list_files` 即看到
    `%SystemDrive%\ProgramData`，事件流中没有对应的文件工具写或
    `run_shell` 命令。
  - 后端 `SnapshotStore` 早已按系统缓存路径排除；缺失的是评测脚本
    `evals/benchmarks/coding/run.mjs` 的快照比对。
  - `run.mjs` 新增 `isSystemCachePath()`：与后端同口径排除
    `%SystemDrive%` / `%SystemRoot%` / `%windir%` / `$env:...` 根与
    `programdata/microsoft/windows/caches` 后缀；`touched` 不再把这些算进
    误改。
- 明确未实现：
  - 没有删除工作区里的字面目录（来源仍在环境/字体缓存，非文件工具）。
  - 没有改后端 `SnapshotStore` 或沙箱环境。

## 修改内容

- `evals/benchmarks/coding/run.mjs`：系统缓存路径过滤。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `node --check evals/benchmarks/coding/run.mjs` | **0** | 语法通过 |
| 星火 daily 复跑 | **3/3 解出，passRate 100%，testPassRate 100%** | 216,128 tokens（较基线 686,764 **-68.5%**） |
| 报告 | `evals/benchmarks/daily/report-arch08b-filtered-spark.json` | 无 unexpectedTouched |

## 风险与需要审查的点

- **未修来源**：字面 `%SystemDrive%` 目录仍会出现在工作区，只是不再污染评测
  判分；若产品侧要清理，需另查字体缓存/沙箱环境。
- **口径一致性**：`run.mjs` 现在与后端 `SnapshotStore`、`evals/compare.mjs`
  同一排除规则；三处以后应同步维护。
- **不是产品改动**：本卡只改评测装置。

## 建议人工验收

1. 重跑一次星火 daily，确认 `passRate=100%`、无 unexpectedTouched。
2. 若要在产品侧清掉该目录，再单开一张卡排查环境/字体缓存来源。
