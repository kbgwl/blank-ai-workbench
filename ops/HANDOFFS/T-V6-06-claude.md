# T-V6-06 开发交接单（产物预览 Phase D：HTML/ZIP/旧格式/门禁）

## 任务与范围

- 已实现：
  - HTML 资源包：本地 CSS 内联、CSS/图片 data URI、外部/越界资源移除、脚本/iframe/
    object/embed/base/on* 剥离、严格 CSP、资源数量/字节上限。
  - ZIP 目录预览：不解压，列条目/大小，标记路径穿越、解压炸弹风险与条目截断。
  - 旧 Office（.doc/.xls/.ppt）继续走对应 Office COM；前端从 download_only 后台
    升级页面预览，失败保留下载回退。
  - ODS/ODT/ODP 明确提示需要 LibreOffice，不假渲染。
  - CI 新增 Windows `preview-renderers` job：能力逐项打印 + 安全降级测试。
- 明确未实现：
  - HTML 的 SVG/字体/`srcset` 内联；ZIP 解压后文件预览。
  - 服务端 PNG 生成（缩略图仍由前端 PDF.js 画）。
  - Excel 打印区域/分页归一化。
  - 后端全量回归。

## 修改内容

- `services/api/src/blank_api/services/html_preview.py`：HTML 安全资源包。
- `services/api/src/blank_api/services/archive_preview.py`：ZIP 目录清单。
- `services/api/src/blank_api/services/artifact_preview.py`：HTML/ZIP/ODS/旧 Office
  分支接入。
- `services/api/src/blank_api/api/routes/files.py`：预览消息按 HTML/ZIP/Office 区分。
- `services/api/tests/test_artifact_phase_d_v6.py`：HTML/ZIP/API/ODS/旧格式测试。
- `web/src/components/bot/panel.tsx`：旧 Office download_only 也会后台升级。
- `.github/workflows/ci.yml`：Windows 预览渲染器能力/降级门禁。
- `docs/NEXT-DEV-v6-CLAUDE-UPGRADE.md`：Phase D 进度。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 预览/Office/文件相关 pytest | 通过 | **48 passed** |
| 前端全量单测 | 通过 | **504 passed** |
| tsc / lint / build | 通过 | 桌面导出含 worker |
| 真实 HTML API | 通过 | CSS/图片 data URI；无 script/外链；CSP；临时项目已删 |
| 浏览器 HTML | 通过 | 文件标签页显示 iframe；本地 CSS 生效；脚本被剥离；截图 `data/phase-d-html.png` |
| CI YAML | 通过 | PyYAML 解析成功 |
| Office 进程 | 通过 | 无残留 |

## 风险与需要审查的点

- HTML 打包是静态近似：不执行脚本，不内联 SVG/字体，复杂 `<picture>/srcset`
  仍可能缺图；已通过 warning 说明。
- ZIP 只列目录、不解压；压缩炸弹/路径穿越只标记，不提供内容。
- 旧 Office 依赖对应 Office COM；没有对应应用时降级下载。
- ODS/ODT/ODP 需要 LibreOffice，当前没有接入，明确不可用。
- CI 的 Windows runner 通常没有 Office，这一格验证的是“如实报不可用 + 安全降级”，
  不等于验证真实页面渲染；真实渲染靠本机手工验收。
- 后端全量仍未跑。

## 建议人工验收

1. 打开含本地 CSS/图片的 HTML 产物：样式与图片应出现，脚本不执行，外链图片不加载。
2. 打开 ZIP：右侧显示目录清单（不是空白/下载提示），可疑路径有 warning。
3. 打开 `.doc/.xls/.ppt`：有 Office 时应升级为真实页面；没有时保留下载回退。
4. 打开 ODS：明确显示“需要 LibreOffice”，不显示假页面。
5. 在 CI 的 `preview-renderers` job 里确认能力输出与安全降级测试。
