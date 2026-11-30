# T-V6-04 开发交接单（预览布局细化 + PPT 生成模板）

## 任务与范围

- 已实现：
  - 预览默认“适应宽度”，页面放大到可用宽度；
  - 底部增加“适应宽度 / 适应高度 / 全屏”切换；
  - 右侧画布改为更浅的渐变背景；
  - 缩略图栏变窄（64px），可折叠，折叠后页面占满；
  - PPTX 生成模板统一 16:9：标题/副标题/主体（要点、数据卡、表格、原生图表）/
    底部结论区/页脚；表格行高不再被撑满，字体放大；卡片去阴影；图表统一配色并
    显示数据标签；要点在剩余区域垂直居中，避免内容全挤在顶部；
  - `doc_write` 描述与系统提示词同步说明结构化字段，引导模型走统一模板而不是自己
    写 python-pptx 脚本；
  - 补齐 `doc_read` / `doc_write` 的 registry deferred 登记与搜索别名（48d3251 的遗留）。
- 明确未实现：
  - 模板只约束 `doc_write` 路径；模型仍可自行写 python-pptx 脚本绕过。
  - 长文本/超多要点的自动缩放与溢出测量未做；当前限制卡片 4 个、表格 8×6。
  - DOCX/XLSX 页面级渲染（Phase C）仍未做。
  - 后端全量回归。

## 修改内容

- `web/src/components/bot/pdf-view.tsx`：适应宽度/高度、渐变画布、64px 可折叠缩略图、
  底部工具条；默认适应宽度。
- `web/src/components/bot/file-preview.tsx`：视觉预览顶栏改为“文件名 + PowerPoint
  高保真 + 下载”，警告收进 ⚠ 悬停提示。
- `services/api/src/blank_api/services/tools/office_pptx.py`：新增统一 PPT 模板。
- `services/api/src/blank_api/services/tools/office.py`：`_write_pptx` 调用新模板；
  `doc_write` 说明补结构化字段。
- `services/api/src/blank_api/services/agent/prompts.py`：PPT 版式层级、字号、总结区、
  doc_write 字段引导。
- `services/api/src/blank_api/services/tools/registry.py`：doc_read/doc_write deferred
  与别名补齐。
- `services/api/tests/test_office_pptx_v6.py`：新增模板结构/可读字号/边界/坏图表测试。
- `services/api/tests/test_output_styles_v47.py`、`test_prompt_parts_v427.py`：
  更新 42d8d51 遗留的提示词哈希与“coding 最大块”判据。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| 办公工具 + PPT 模板 | 通过 | 7 passed |
| 提示词/场景/办公组合 | 通过 | **88 passed** |
| 前端全量单测 | 通过 | **504 passed** |
| tsc / lint / build | 通过 | 0 error / 0 warning；桌面导出含 worker |
| 浏览器预览 | 通过 | 缩略图 14→0→14；适应宽度/高度/全屏均在；console 0 |
| 样例 PPT | 通过 | 4 页；封面/数据卡+总结/表格/图表；PNG 已导出检查 |
| 进程清理 | 通过 | 导出后无 POWERPNT 残留 |

截图：`data/phaseb-pptx-14p.png`。样例 PNG：
`E:\env\blank-tmp\sample-v6-png\幻灯片1-4.PNG`（临时，不入库）。

## 风险与需要审查的点

- “适应高度”在窄面板里会让页面宽于可视区，需要横向滚动；这是按高度放大的预期行为。
- PPT 模板只对 `doc_write` 生效；模型若坚持自己写 python-pptx 脚本，版式不受控。
  提示词已明确要求优先用 `doc_write`，但没有执行层硬拦。
- 固定字号/卡片/表格上限在极端长文本下仍可能溢出；当前用文本边界测试兜底，
  未做真实渲染的逐页溢出测量。
- `doc_read/doc_write` 改为 deferred 后，普通对话不再常驻；依赖 tool_search 拉取。
  这是测试与原本设计一致的登记，但会影响模型发现工具的首轮行为。

## 建议人工验收

1. 打开 14 页 PPTX：默认适应宽度；点缩略图折叠/展开；点适应高度、适应宽度、全屏。
2. 看预览顶部：文件名、PowerPoint 高保真、下载；警告可悬停查看。
3. 用 `doc_write` 生成一份含 cards/table/chart/summary 的 PPTX，打开确认：
   标题/正文/数据卡/结论/页脚分层，表格行高紧凑、字号可读，内容没有全挤在顶部。
4. 用同一份内容再生成一次，确认原文件可覆盖、备份与产物登记仍正常。
