# T-V6-05 开发交接单（产物预览 Phase C：DOCX/XLSX 页面渲染）

## 任务与范围

- 已实现：
  - 通用 Office 渲染器：PowerPoint / Word / Excel COM → PDF；只读、禁用宏、无窗口、
    120 秒超时、200MB/200 页上限、失败分类。
  - Word `SaveAs2` 导出、Excel `ExportAsFixedFormat` 导出；纯 ASCII PowerShell 脚本；
    退出后按启动前 PID 快照清理本次新起的 Office 进程。
  - 缓存键按 renderer 分开；`/artifact-preview` 覆盖 docx/doc/xlsx/xls/pptx/ppt；
    缺失渲染器时退回结构化预览 + 下载。
  - 前端 DOCX/XLSX 先内容预览、后台升级页面预览；顶栏显示 Word/Excel 高保真。
  - 渲染器能力接口拆为 powerpoint_com / word_com / excel_com。
- 明确未实现：
  - HTML 资源包、旧 Office/ODS/SVG/ZIP（Phase D）。
  - 服务端页面 PNG；缩略图仍由前端 PDF.js 画。
  - Excel 打印区域/分页的额外归一化；按文件自身页面设置导出。
  - 后端全量回归。

## 修改内容

- `services/api/src/blank_api/services/artifact_render.py`：通用 Office 渲染器。
- `services/api/src/blank_api/services/renderers/office_word.ps1`、
  `office_excel.ps1`：新渲染脚本。
- `services/api/src/blank_api/services/artifact_preview.py`：通用缓存/构建函数、
  能力探测拆分。
- `services/api/src/blank_api/api/routes/files.py`：DOCX/XLSX 走通用渲染。
- `services/api/tests/test_artifact_render_v6.py`、`test_artifact_preview_v6.py`：
  Word/Excel 缓存、渲染器映射、降级与能力接口。
- `web/src/components/bot/panel.tsx`、`file-preview.tsx`：DOCX/XLSX 后台升级与徽标。
- `docs/NEXT-DEV-v6-CLAUDE-UPGRADE.md`：Phase C 进度。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 预览/Office 相关 pytest | 通过 | **31 passed** |
| 前端全量单测 | 通过 | **504 passed** |
| tsc / lint / build | 通过 | 桌面导出含 worker |
| 真实 DOCX API | 通过 | 8 页 / PDF 310,892 字节 / sha256 不变 |
| 真实 XLSX API | 通过 | 3 页 / PDF 96,688 字节 / 临时项目已删 |
| 浏览器 DOCX | 通过 | 文件标签页显示 `Word 高保真`、`1 / 8`、9 个 canvas |
| 浏览器 XLSX | 通过 | 文件标签页显示 `Excel 高保真`、`1 / 3`、4 个 canvas（含图表） |
| Office 进程 | 通过 | 无 WINWORD/EXCEL/POWERPNT 残留 |

浏览器验收中发现并修复：文件标签页的 `FilePreview` 没有传 `projectId`，导致
`converted_render` 被误判为“没有 PDF 查看器”；已补项目上下文、下载与升级状态。
截图：`data/phasec-docx-8p.png`、`data/phasec-xlsx-3p.png`。

## 风险与需要审查的点

- Office COM 依赖交互式 Windows 桌面会话；服务化/无桌面环境会失败并降级。
- Excel 的页数取决于文件自身打印区域/页面设置；未设置打印区域时可能按默认纸张分页。
- 冻结窗格不影响打印结果；PDF 中不会显示“冻结”交互。
- 进程清理用启动前 PID 快照，只杀本次新起进程，不碰用户已开的 Office。
- 宏已强制禁用；外链/嵌入对象/动画不在 PDF 中保留。
- 后端全量仍未跑。

## 建议人工验收

1. 打开 DOCX 产物：确认显示真实页面、页眉页脚、分页、表格与图片，顶栏为 Word 高保真。
2. 打开 XLSX 产物：确认多工作表、合并单元格、条件格式与图表出现在页面上，顶栏为 Excel 高保真。
3. 对比 PDF 页面与 Office 打开的同一文件，确认页数/分页一致。
4. 关闭 Office 后再点预览，确认失败时显示内容预览 + 下载，不显示假页面。
5. 预览前后对比原文件 sha256 不变。
