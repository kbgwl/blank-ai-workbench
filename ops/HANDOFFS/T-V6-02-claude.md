# T-V6-02 开发交接单（产物预览 Phase A）

## 任务与范围

- 已实现：
  - 新增产物预览契约：`PreviewResult`、`PreviewWarning`、`PreviewPage`、
    `RendererCapability`、`BuiltPreview`；包含 sha256、MIME、mode、fidelity、
    renderer、warnings、original_download_url。
  - `/projects/{id}/file` 始终带 `preview_result`；Office 文本抽取改名为
    `extract_structured_preview`，输出 `structured_preview` + `layout_not_preserved`。
  - 图片 `native_render`（原图，exact）；PDF/SVG/未知二进制 `download_only`；
    HTML `structured_preview` 并声明脚本/相对资源不加载。
  - 新增 `GET /projects/{id}/artifact-preview/capabilities` 渲染器探测。
  - 前端 FilePreview 支持四种 mode、保真度/渲染器/警告展示、原文件下载；
    SVG 不再作为普通图片内联。
- 明确未实现：
  - Phase B/C/D：PDF.js 页面查看器、LibreOffice/Office COM 页面渲染、
    DOCX/XLSX 页面渲染、HTML 资源包、旧格式。
  - 本机未检测到 LibreOffice，也未接入 Office COM；暂无真实页面截图。
  - 新 `artifact-preview` 页面资源接口与缓存（Phase B）。
  - 后端全量回归。

## 修改内容

- `services/api/src/blank_api/services/artifact_preview.py`：新增预览契约与能力探测。
- `services/api/src/blank_api/services/office_preview.py`：`extract_structured_preview`
  新名字，旧名保留兼容。
- `services/api/src/blank_api/api/routes/files.py`：`/file` 返回 `preview_result`；
  新增 capabilities 端点；预览失败/超时退 `download_only`。
- `services/api/tests/test_artifact_preview_v6.py`：新增契约/降级/sha256/API 测试。
- `web/src/components/projects/api.ts`：新增 `PreviewResult` 等类型。
- `web/src/components/bot/preview-result.ts`：模式/保真度/警告纯函数。
- `web/src/components/bot/file-preview.tsx`：四模式分流、警告、下载、错误提示。
- `web/src/components/bot/panel.tsx`：原文件下载、图片预览下载、SVG 改走下载分支。
- `web/src/components/bot/preview-result.test.ts`：前端纯函数测试。
- `docs/NEXT-DEV-v6-CLAUDE-UPGRADE.md`：记录 Phase A 进度与 Phase B 待办。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 预览/文件/项目相关 pytest | 通过 | 114 passed（含新增 9 条） |
| `pnpm -C web test` | 通过 | 503 passed |
| `pnpm -C web exec tsc --noEmit` | 通过 | 无输出 |
| `pnpm -C web lint` | 通过 | 0 error / 0 warning |
| `pnpm -C web build` | 通过 | 17/32 页面注入严格 CSP |
| 渲染器探测 | structured/image 可用 | libreoffice、office_com、pdfjs 不可用 |
| 真实产物（docx） | 通过 | 73 段 / 9 表 / 9006 字符；structured_preview + layout_not_preserved |
| 真实产物（pptx） | 通过 | 14 页 / 5240 字符；structured_preview + layout_not_preserved |

## 风险与需要审查的点

- 本机没有 LibreOffice，Phase B 的 PPTX→PDF 真实页面回归需要先安装/配置渲染器；
  不能在没有渲染器时把结构化预览说成通过。
- `/file` 现在对每个文件计算 sha256；超大文件可能触发 15 秒预览超时，已降级为
  `download_only`，不会修改原文件。
- PDF/SVG 目前只能下载；这是 Phase A 的明确边界，不是渲染成功。
- `converted_render` 已在前端分流，但 Phase A 没有页面资源，遇到时显示下载兜底。

## 建议人工验收

1. 打开一个 DOCX/PPTX/XLSX 产物：顶部应显示“内容预览 · 版式有限”及具体原因，
   右侧有“下载原文件”，不再是“按原文档版式预览”。
2. 打开 PDF/SVG/未知二进制：应显示“原文件下载”与原因，不再只显示“二进制文件”。
3. 打开图片：显示“原生渲染 · 原版式”，下载按钮可拿到原文件。
4. 调用 `GET /api/v1/projects/{id}/artifact-preview/capabilities`，确认渲染器能力
   与本机实际安装一致。
5. 预览前后对比原文件 sha256 不变。
