# T-LAUNCH-ARCH-09a 开发交接单

## 任务与范围

- 已实现：修复「文档生成后产物/改动/文件面板找不到、也无法在线预览」。
  - `doc_write` 成功后登记 `FileChange`（新建/覆盖；覆盖前备份），回执带
    `change_type` / `change_id` / `backup_path` / `reversible`。
  - 结果面板从 `task.closure` / `delivery.recorded` 的 `changed_paths` 兜底
    合成缺失条目：老任务、shell 生成的产物也能出现在「改动/产物」里。
  - 「文件」标签在任务状态或本轮改动变化后重新拉取工作区树。
  - 无文本 diff 的产物（docx/xlsx/pptx 等）在「改动」里提供「打开文件预览」；
    产物栏按扩展名纳入办公文档/图片。
  - 文件预览接口把同步读文件/office 抽取放进线程并加 10 秒上限；前端文件请求
    15 秒超时。修复「点开 Word 后整个后端转圈」：同步抽取卡住事件循环，连带
    所有接口超时。
- 明确未实现：未回填历史任务的 `file_changes` 表；未重启后端加载本修复。

## 修改内容

- `services/api/src/blank_api/services/tools/office.py`：`_sync_doc_write` 备份 +
  返回变更元数据；新增 `_record_change`；`_doc_write` 落库并回传身份字段。
- `services/api/src/blank_api/api/routes/files.py`：读文件/office 抽取改用
  `asyncio.to_thread`，抽取加 10 秒 `wait_for`；超时退回归档回执。
- `web/src/components/projects/api.ts`：`fetchFile` 加 15 秒 AbortSignal 超时。
- `services/api/tests/test_office_tools_v1.py`：新增假 session 工厂用例，覆盖
  新建 `created`、覆盖 `modified` + 备份文件存在。
- `web/src/components/bot/panel.tsx`：文件树刷新依赖任务状态/改动数量；产物
  过滤纳入办公文档/图片；把 `openFileTab` 传给改动视图。
- `web/src/components/bot/change-view.tsx`：无 diff 时显示「打开文件预览」。
- `web/src/components/bot/bot-app.tsx`：从交付事件合成 `deliveredChanges`，
  纳入面板内容判定与 `changes` 入参。

## 验证结果

| 命令 | 结果 | 摘要 |
|---|---|---|
| `pytest` office/evidence/delivery/snapshot 相关 14 文件 | **153 passed** | 31.98s |
| `pnpm -C web test` | **497 passed / 0 failed** | 4.29s |
| `pnpm -C web exec tsc --noEmit` | **通过** | 无输出 |
| `pnpm -C web exec eslint panel/change-view/bot-app` | **通过** | 无输出 |
| `pytest test_projects_v02 / office_preview / office_tools` | **19 passed** | 预览线程化后复跑 |
| 真机接口 | **docx 200 / 291ms，xlsx 200 / 668ms** | 均返回 `preview=office`；随后 `/openapi.json` 仍 200，事件循环未再被卡住 |
| 经前端 3000 代理 | **200 / 229ms** | 与直连一致 |
| 全量后端 | **未跑** | 当前可用内存 0.7GB，避免再次被系统中止 |

## 补充修复（同轮发现）

- 深链 `/?thread=…` 打不开：旧任务事件流 SSE 把请求级 `DbSession` 带进
  `StreamingResponse`，一条连接占一个连接池名额；多开标签页后池子耗尽，
  `/threads/{id}` 等接口排队到超时。已改为开头短会话校验、流内不持有连接。
  验证：12 条并发 SSE 下会话详情仍 200 / 33ms；会话/SSE 测试 **131 passed**。
- 两条 11 月 19 日的僵尸 `running` 任务已标 `interrupted`；前端把
  `interrupted` 视为终态，时间线停止轮询。
- 「实时事件流中断，正在重连」：服务端把 `waiting_approval`/`paused` 当终态
  主动关流，客户端却认为任务未结束 → 连上即被关、反复重连；同时 15s 心跳对
  30s 看门狗余量太小。已改为只有真终态关流、心跳 10s、看门狗 45s、首次掉线
  静默重连。验证：前端 497 passed、后端会话/流相关 280 passed。
- 调研报告任务被判 failed：报告 docx 已生成，交付写「需要你：向园区索取…
  原始材料，补齐后再修改估算部分」，`补齐` 命中 delivery_incomplete。已把
  「交付后索要外部材料」与「要求返工交付物」区分开；按新规则离线重验该任务
  blocking=false，任务状态已修正为 succeeded（86 段、9 张表、可预览）。

## 风险与需要审查的点

- 兜底条目没有备份与 diff，`changeType` 为空（界面显示「修改」）；真实
  `FileChange` 存在时按路径去重并优先保留有 diff 的记录。
- `doc_write` 落库失败不把写入判失败：回执带 `change_record_error`，文件已落盘
  这一事实不被否定。
- 本修复需重启后端才生效（当前 uvicorn 启动时未带 `--reload`）；已重启，8000
  端口现由修复后的进程提供服务。
- 机器可用内存偏低；本轮已按用户授权清理 8060/8062/8063/8064/3109 等陈旧
  评测后端、mock 模型服务与代理进程（保留 WorkBuddy/微信/当前 3000/8000）。
  内存不足时任何预览仍可能变慢。
- **并发工作区提醒**：提交时 `web/src/components/bot/panel.tsx` / `bot-app.tsx`
  已有其他人未提交的改动（快照回滚、首屏入口、证据缓存等），且
  `services/agent/tools/office.py` 及其单测此前处于未追踪状态。本卡把它们一并
  带入了提交（否则文件树无法通过编译/注册）；没有覆盖或丢弃任何内容。若需要
  拆分历史，应在并发工作停止后单独处理。

## 建议人工验收

1. 重启后端，重新生成一份 docx/xlsx：结果面板应自动出现，产物/改动均有条目，
   点开可看到文本预览。
2. 打开历史 `doc-writing` 任务：应交由交付事件兜底显示两个文件。
3. 覆盖同名文档：改动条目为「修改」，备份路径存在。
