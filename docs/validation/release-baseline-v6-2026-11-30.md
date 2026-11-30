# v6 Release Baseline — 2026-11-30

基线版本：`0.11.2`  
本轮范围：Phase 0 基线、完全访问最小放开、产物预览 A–D（PPTX/DOCX/XLSX/PDF/HTML/ZIP）。

## 结果

| 检查 | 结果 | 证据 / 说明 |
|---|---|---|
| 版本一致性 | 通过 | `node scripts/check_versions.mjs`，0.11.2 三处一致 |
| 后端全量 A 段（202 文件） | **2664 passed / 3 failed** | `logs/pytest-v6-final2-a.log`，22:03 |
| 后端全量 B 段（201 文件） | **2573 passed / 24 skipped** | `logs/pytest-v6-final3-b.log`，13:20 |
| 后端合计 | **5237 passed / 24 skipped / 3 failed** | 3 项均为 `test_browser_check_v427` 已知提权临时目录环境红，非本轮回归 |
| 前端单测 | **504 passed** | `pnpm -C web test` |
| 前端类型检查 | 通过 | `pnpm -C web exec tsc --noEmit` |
| 前端 lint | 通过 | `pnpm -C web lint`，0 error / 0 warning |
| 前端生产/桌面静态构建 | 通过 | 32/32 页面注入 CSP；`out/pdf.worker.min.mjs` 1,271,915 字节 |
| CLI | **6 passed** | `packages/cli` |
| 桌面端 | **104 passed** | `desktop/tests/*.test.cjs` |
| API 健康 | 200 | `/api/v1/health`，database connected |
| 权限/审批/沙箱专项 | 825 passed / 14 skipped | 完全访问最小放开时记录 |
| 预览/Office/文件专项 | 48 passed | 含 HTML/ZIP/Office 降级 |
| 工具注册/检索/预算专项 | 109 passed | 含 doc_read/doc_write 注册修复 |

## 产物预览真机验收

| 文件 | 渲染器 | 结果 |
|---|---|---|
| `北邮国昊调研报告.pptx` | PowerPoint COM → PDF → PDF.js | 14 页 / 960×540pt / PDF 511,904 字节；浏览器 `1 / 14`、15 canvas |
| `北邮国昊调研报告.docx` | Word COM → PDF → PDF.js | 8 页 / A4 / PDF 310,892 字节；浏览器 `1 / 8`、9 canvas |
| XLSX 样例 | Excel COM → PDF → PDF.js | 3 页 / PDF 96,688 字节；含多工作表、冻结窗格、合并单元格、条件格式、原生图表；浏览器 `1 / 3`、4 canvas |
| HTML 样例 | 安全资源包（CSS/图片 data URI） | iframe 正常；本地样式生效；script/外链被剥离；CSP 存在 |
| ZIP 样例 | 目录清单（不解压） | 单元测试通过；路径穿越/炸弹风险有 warning |
| PDF / 图片 | PDF.js / 浏览器原图 | 原生页面；原文件下载 |

- 原文件 sha256 预览前后不变；渲染后无 WINWORD/EXCEL/POWERPNT 残留。
- 截图：`data/phaseb-pptx-14p.png`、`data/phasec-docx-8p.png`、`data/phasec-xlsx-3p.png`、`data/phase-d-html.png`。
- 转换限制：Office COM 需要交互式 Windows 桌面；动画/音视频/宏/外链/交互不保留；Excel 分页依赖文件自身页面设置。

## 未运行 / 已知边界

- 3 项 `browser_check` 环境红来自 pytest 提权临时目录 ACL，历史记录一致；未为通过而修改。
- 未运行：完整 `check.sh` journey、桌面打包自检（`verify-package`）、数据库迁移 roundtrip、独立 sandbox matrix、真实模型评测、token/cost ledger。
- CI 新增的 Windows `preview-renderers` job 只做了 YAML 解析，尚未在 GitHub runner 实跑；托管 runner 通常无 Office，验证的是“如实报不可用 + 安全降级”。
- 后端全量分 A/B 两段执行，未在单个 pytest 进程内复跑。
