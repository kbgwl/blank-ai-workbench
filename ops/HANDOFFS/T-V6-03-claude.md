# T-V6-03 开发交接单（产物预览 Phase B：PPTX → PDF → PDF.js）

## 任务与范围

- 已实现：
  - PowerPoint COM 只读导出 PDF：独立 PowerShell 子进程、无窗口、禁用宏、
    120 秒超时杀进程树、200MB/200 页上限、结构化失败分类。
  - 页面缓存：sha256 + 渲染器 + 版本 + 参数为键；目录在 `services/api/data/preview-cache`
    （`BLANK_PREVIEW_CACHE_DIR` 可覆盖），TTL 7 天、最多 64 条；不碰用户产物。
  - `GET /artifact-preview?path=...`：PPTX/PPT 返回 `converted_render`，失败降级结构化。
  - `GET /artifact-preview/{preview_id}/document.pdf`：项目鉴权、preview_id 校验。
  - PDF 原生文件改为 `native_render`，交给 PDF.js。
  - 前端 PDF.js：逐页 canvas、缩略图、页码、上下页、缩放、适应宽度、重试、下载。
  - `pdfjs-dist` 与 worker 准备脚本；桌面静态导出包含 worker。
- 明确未实现：
  - DOCX/XLSX 页面级渲染（Phase C）；HTML/旧格式（Phase D）。
  - 服务端页面 PNG 生成；当前缩略图由前端 PDF.js 画。
  - LibreOffice 渲染链；本机未安装，也未接入。
  - 后端全量回归。

## 修改内容

- `services/api/src/blank_api/services/artifact_render.py`：COM 探测、PowerShell
  子进程、PDF 校验与失败分类。
- `services/api/src/blank_api/services/renderers/office_powerpoint.ps1`：纯 ASCII
  COM 导出脚本（PowerShell 5.1 对无 BOM UTF-8 中文注释会截断脚本）。
- `services/api/src/blank_api/services/artifact_preview.py`：页面缓存、visual preview、
  PDF native 分支、document URL、TTL/容量清理。
- `services/api/src/blank_api/api/routes/files.py`：两个新接口。
- `services/api/src/blank_api/config.py`：`preview_cache_dir`。
- `services/api/tests/test_artifact_render_v6.py`：缓存/页数/降级测试。
- `web/src/components/bot/pdf-view.tsx`：PDF.js 查看器与缩略图。
- `web/src/components/bot/file-preview.tsx`、`panel.tsx`：visual 分支、后台升级、
  加载/失败/下载。
- `web/src/components/projects/api.ts`、`preview-result.ts`：页面预览类型与 URL 解析。
- `web/scripts/prepare-pdfjs.mjs`、`build.mjs`、`package.json`、`.gitignore`：
  worker 复制与构建接线。
- `docs/NEXT-DEV-v6-CLAUDE-UPGRADE.md`：Phase B 进度。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 预览/鉴权/设置相关 pytest | 通过 | **147 passed** |
| 前端全量单测 | 通过 | **504 passed** |
| tsc / lint / build | 通过 | 0 error / 0 warning；17/32 页面 CSP |
| 桌面静态导出 | 通过 | `out/pdf.worker.min.mjs` 1,271,915 字节 |
| 真实 PPTX 接口 | 通过 | 14 页、960×540、PDF 511,904 字节、sha256 不变 |
| 浏览器验收 | 通过 | 转换渲染 · 高保真；1 / 14；15 canvas；console 0 |
| 进程清理 | 通过 | 渲染后无 POWERPNT 残留 |

截图：`data/phaseb-pptx-14p.png`。

## 风险与需要审查的点

- Office COM 依赖交互式 Windows 桌面会话；服务化/无桌面环境会失败并降级。
- PowerPoint 转换不保留动画、音视频、宏、外链与交互；已在 warning 明示。
- COM 导出不是逐页 PNG，后端只缓存 PDF；缩略图/页面由前端 PDF.js 绘制。
- 缓存 preview_id 是受项目鉴权保护的摘要，不是公开 CDN URL；不要把它当匿名资源。
- 渲染线程通过 `asyncio.to_thread` 承担，等待超时不会强杀线程；内部子进程有
  120 秒硬超时和进程树清理。
- 后端全量仍未跑。

## 建议人工验收

1. 打开含 14 页 PPTX 的会话，确认右侧显示实际页面、14 个缩略图、`1 / 14`。
2. 点下一页/缩略图/缩放/适应宽度，确认页面重绘。
3. 点“下载原文件”，确认大小与原文件一致。
4. 把 PowerPoint 关掉或改用无桌面会话，确认降级为内容预览 + 下载，而不是假页面。
5. 对比预览页与 PowerPoint 打开的同一页，确认文字/图片/图表位置一致。
