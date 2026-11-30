# 空白格 AI 操作台 v6 开发升级文档

> 面向 Claude 的执行文档。目标不是继续堆功能，而是把现有能力收口成一条稳定、可解释、可恢复、可发布的产品主链路。
>
> 当前版本：0.11.2
>
> 当前代码基线：`main`，工作区应保持干净后再开始本计划。

---

## 1. 先给结论

项目已经从原型进入产品化阶段，当前不是“功能不够”，而是“核心链路过于复杂、权限语义和用户体感没有完全对齐”。

目前已经具备：

- Web、Electron、CLI 三种入口；
- LangGraph Agent 工作流；
- 计划 → 执行 → 验证 → 修复 → 交付闭环；
- 文件、命令、测试、浏览器检查、文档产物等工具；
- 审批、会话授权、前缀规则、不可逆操作保护；
- Docker、Windows Job Object、Restricted Token、AppContainer 沙箱；
- 独立 worker、租约、暂停、恢复、崩溃续跑；
- 证据包、验证事实、防止“假成功”的交付机制；
- 大量后端、前端、桌面端和评测测试。

当前最优先的升级方向：

1. 修复“完全访问仍然反复要求确认”的核心体验问题；
2. 固化任务/run/审批/交付状态机；
3. 把 AgentRuntime、执行节点、任务路由和前端 API 契约进一步解耦；
4. 建立唯一 release baseline，不再依赖分散的历史验收记录；
5. 做真实故障演练，验证不会重复执行、错误报成功或丢失审批。

---

## 2. 当前代码规模和结构

代码盘点结果：

| 区域 | 规模 | 说明 |
|---|---:|---|
| `services/api/src/blank_api` | 310 个文件 | FastAPI、Agent、工具、权限、沙箱、worker、模型适配器 |
| `services/api/tests` | 424 个文件 | 单测、集成测试、变异电池、平台边界测试 |
| `web/src` | 218 个文件 | Next.js 页面、任务时间线、设置、项目、团队、预览 |
| `evals` | 335 个文件 | coding/daily/UI/团队/真实模型评测 |
| `desktop` | 29 个文件 | Electron 主进程、更新、通知、启动、签名策略 |
| `scripts` | 25 个文件 | 启动、回归、冒烟、打包、指标和评测脚本 |
| `packages/cli` | 5 个文件 | CLI 入口和 CLI 测试 |

目前最大的源文件包括：

- `services/api/src/blank_api/services/agent/runtime.py`：约 2400 行；
- `services/api/src/blank_api/services/subagent.py`：约 2300 行；
- `services/api/src/blank_api/services/agent/nodes/execute.py`：约 2250 行；
- `services/api/src/blank_api/api/routes/tasks.py`：约 1500 行；
- `services/api/src/blank_api/services/permissions.py`：约 1550 行；
- `services/api/src/blank_api/services/tools/shell.py`：约 1450 行；
- `web/src/components/tasks/api.ts`：约 2150 行；
- `desktop/main.cjs`：约 1580 行。

`graph.py` 已经从约 9457 行拆到约 514 行，这是正确方向，但不能把拆文件本身当成架构完成。复杂度目前主要转移到了 `runtime.py`、`execute.py`、`subagent.py`、`tasks.py` 和前端 API adapter。

---

## 3. 当前架构概览

### 3.1 后端主链路

```text
HTTP / Web / Desktop / CLI / IM
        ↓
API routes / worker / orchestration
        ↓
AgentRuntime
        ↓
LangGraph
  plan → execute → validation → review → summarize → finish
        ↓
ToolGateway
        ↓
authorization
  safety boundary → permission policy → strict review
        ↓
tools
  filesystem / shell / tests / git / browser / MCP / subagent
        ↓
sandbox / workspace / worktree / event recorder
        ↓
evidence / delivery / notifications / UI timeline
```

### 3.2 当前主要边界

1. `AgentRuntime` 负责运行前准备、上下文、模型、工具、恢复、目标、记忆、Hook、证据和收尾，职责过多。
2. `ToolGateway` 既是工具注册表、参数校验器、权限入口、执行入口，也是审计和结果裁剪入口。
3. `PermissionPolicy` 同时维护模式、会话授权、前缀授权、工具范围、拒绝记录和自动化模式。
4. `SafetyPolicy` 负责能力边界，但部分“要不要确认”的判断和 `PermissionPolicy` 有交叉。
5. 前端 `tasks/api.ts` 承担大量后端事件兼容和字段推断。
6. API 进程和独立 worker 共享 durable run，但恢复、通知和团队轮次仍有多个进程内循环。

### 3.3 v6 的目标边界

```text
execution/
  run_service.py
  worker.py
  lease.py
  recovery.py

agent/
  runtime.py
  session.py
  model.py
  context.py

governance/
  authorization.py
  permissions.py
  approvals.py
  safety.py

workspace/
  filesystem.py
  worktree.py
  snapshot.py
  diff.py

validation/
  verifier.py
  gates.py
  evidence.py
  delivery.py

platform/
  sandbox/
  providers/
  notifications/
```

这不是要求一次性重命名所有目录，而是要求新代码按这些边界依赖，禁止新的跨域内部 import。

---

## 4. P0：修复“完全访问仍反复确认”

这是本次最重要的用户体验问题，必须优先于其它架构重构。

### 4.1 用户看到的现象

用户在界面选择“完全访问”后，Agent 连续执行以下类型的动作时仍然反复弹审批：

- 连续编辑多个工作区文件；
- 连续执行多个普通命令；
- 连续运行测试、构建或检查；
- 连续安装依赖；
- 同一个任务内多次调用不同工具；
- 模型在失败修复回路中重复调用工具。

用户的合理预期是：

> 我已经明确选择完全访问。只要动作没有触发硬安全边界或不可逆操作，就不应该每次重新点确认。

### 4.2 当前实际判定链

当前一次工具调用大致经过以下顺序：

```text
ToolGateway.execute
    ↓
authorization.authorize
    ↓
SafetyPolicy.gate
    ↓
PermissionPolicy.decide
    ↓
strict review / approval matrix / session grant / prefix grant
    ↓
approval.required 或直接执行
```

涉及的核心文件：

- `services/api/src/blank_api/services/authorization.py`
- `services/api/src/blank_api/services/permissions.py`
- `services/api/src/blank_api/services/safety.py`
- `services/api/src/blank_api/services/tools/gateway.py`
- `services/api/src/blank_api/services/agent/approval.py`
- `services/api/src/blank_api/services/session_grants.py`
- `web/src/components/bot/composer.tsx`
- `web/src/components/tasks/approval.tsx`

### 4.3 当前反复确认的根因

#### 根因 A：完全访问仍被动作分类矩阵拦截

`PermissionPolicy.decide()` 在 `MODE_BYPASS` 下仍会进入自动化动作矩阵。对安装依赖、删除、推送、部署、数据库迁移等动作，矩阵可能返回 `ASK`。

这使得“完全访问”实际上变成：

```text
普通动作：可能自动
环境动作：批一次后局部记忆
高风险动作：仍然问
不可逆动作：一定问
跨工作区写：一定问
```

这套设计安全上有道理，但产品文案把它叫作“完全访问”，用户会自然理解成“普通任务执行不用再逐条确认”。

#### 根因 B：安装依赖只按有限动作类别记忆

当前 `_REMEMBERABLE_ACTION_KINDS` 只有：

```python
{"install_dependency"}
```

而且会话记忆依赖：

- 动作分类是否识别成功；
- 命令是否是同一类；
- 复合命令是否可以安全归类；
- `approval_key` 是否完全一致；
- 是否包含管道、重定向、解释器嵌套。

因此模型连续执行两条看起来都像安装依赖的命令，仍可能出现第二张审批卡。

#### 根因 C：命令前缀规则对复杂命令故意变窄

`memo_rule()` 和 `covered_by_rules()` 对管道、重定向、解释器载荷、复合命令采取保守处理。安全上避免了“批准一条命令后误放宽另一条命令”，但会造成以下体感：

```text
pip install a
pip install b | tee install.log
python -m pip install c
```

这三条在用户看来都是装依赖，但前缀记忆可能完全不同，甚至第二条不进入可记忆规则。

#### 根因 D：跨工作区写操作被单独强制确认

`SafetyPolicy.gate()` 对工作区外的写操作返回 `scope:outside_write`；`authorization.authorize()` 又会再次检查 `approved_actions` 和显式授权。

这意味着：

- 工作区内普通编辑：应该由完全访问自动放行；
- 工作区外读取：完全访问下可以自动放行；
- 工作区外写入/删除：当前设计要求逐次确认；
- 单次宿主越界：当前设计要求逐次确认。

如果用户把“完全访问”理解为“宿主机全部访问”，当前设计必然产生预期落差。

#### 根因 E：多个入口可能使用不同的权限快照

权限模式需要同时经过：

- 前端选择器；
- `/tasks` 或 `/threads` 请求；
- `RunRequest`；
- `PermissionPolicy.build()`；
- worker 恢复 payload；
- checkpoint 重建；
- resume 请求。

只要其中一个入口没有带 `mode=bypass`，或者恢复时回落到 `default`，用户就会看到“刚才选择了完全访问，下一轮又开始询问”。

### 4.4 v6 对“完全访问”的明确产品定义

必须把“完全访问”拆成两个概念，不再用一个模糊词覆盖两种能力。

#### 模式一：完全访问（工作区内）

用户明确选择后：

- 工作区内读文件：自动；
- 工作区内写文件：自动；
- 工作区内编辑/补丁：自动；
- 工作区内运行普通命令：自动；
- 工作区内运行测试/构建：自动；
- 工作区内使用 Git 普通命令：自动；
- 同一任务内安装依赖：自动；
- 普通高风险但可回滚动作：自动；
- 模型重试或自动修复调用：自动；
- 不需要因为工具不同而重新确认。

仍然必须保留确认或拒绝：

- 内置禁止项；
- 明确不可逆动作；
- `git push --force`、`git reset --hard`、`git clean -f` 等历史破坏动作；
- 删除根目录、家目录、磁盘、系统目录；
- 关闭或绕过安全边界的动作；
- 工作区外写入/删除，除非用户另行打开宿主级授权；
- 系统级注册表、账户、磁盘、引导、关机等操作。

#### 模式二：宿主机完全访问

这是额外的显式能力开关，不应由普通“完全访问”隐含打开。

用户必须明确看到：

- 将允许工作区外写入；
- 将允许工作区外删除；
- 将降低沙箱文件边界；
- 该授权只适用于当前任务或当前会话；
- 不可逆动作仍然单独确认。

建议暂时不在 v6 第一阶段开放“宿主机完全访问”自动模式，只把边界设计和事件记录做好。

### 4.5 建议的判定顺序

最终唯一判定入口仍然是 `authorization.authorize()`，顺序固定为：

```text
1. 参数校验
2. 内置禁止项 / capability deny
3. 用户 deny 规则
4. 不可逆动作硬闸
5. 沙箱能力边界
6. 完全访问模式
7. 会话授权 / 前缀授权 / 持久规则
8. 默认权限模式
9. strict review 只负责升级，不得把 bypass 普通动作重新降级为 ask
```

关键规则：

```python
if mode == MODE_BYPASS and action_is_allowed_by_safety_boundary:
    return approve(risk, "mode:bypass", resources=resources)
```

但这条规则必须位于：

- 内置禁止项之后；
- 不可逆动作之后；
- 越界能力边界之后；
- 用户明确 deny 规则之后。

不能简单地在函数最前面写：

```python
if mode == "bypass":
    return approve(...)
```

那会绕过安全拒绝、越界控制和不可逆闸门。

### 4.6 v6 具体代码改造要求

#### A. `PermissionPolicy.decide()`

目标：完全访问下，允许边界内的所有非不可逆动作自动执行。

要求：

1. 保留 `ruleset.match("deny", ...)` 的最高优先级；
2. 保留内置禁止项和不可逆动作判断；
3. 保留 `host_bypass` 的能力开关；
4. 在这些硬闸之后，对 `MODE_BYPASS` 直接返回 `mode:bypass`；
5. 不再让 `approval_matrix()` 对普通完全访问动作产生重复 ASK；
6. `install_dependency` 不再需要单独的“批一次”记忆；
7. 保留 `approved_actions` 用于明确的单次审批、越界审批和恢复对账；
8. 完全访问自动执行时，不要向 `approved_actions` 写入伪造的人手批准记录；
9. 事件中明确写 `source=mode:bypass`，不能写成 `action:approved`。

#### B. `authorization.authorize()`

要求：

1. `safety_asks` 在 `mode=bypass` 下不能把普通命令重新变成 `policy:confirm_all`；
2. `scope:outside_write` 必须保持独立，不能被普通 bypass 自动消除；
3. `enforce_strict_review()` 不得对 `mode=bypass` 的普通动作重新升级；
4. 返回的 `Decision` 必须带完整 `resources`；
5. 返回的 `rule` 必须能解释为什么放行或询问；
6. 不要通过修改文案掩盖仍然存在的 ASK。

#### C. `SafetyPolicy.gate()`

要求：

1. `confirm_all_commands` 在非 bypass 模式继续生效；
2. bypass 模式下，工作区内命令不得返回 `policy:confirm_all`；
3. 工作区外只读可以按现有规则自动放行；
4. 工作区外写入必须返回独立的 `scope:outside_write`；
5. 内置禁止项始终 deny，不允许 bypass 覆盖；
6. 每个 verdict 都必须包含 `rule`、`reason`、`scope` 和 `resources` 所需信息。

#### D. ToolGateway

要求：

1. 完全访问下连续执行 20 次普通工具调用时，不得产生 `approval.required`；
2. 不同工具之间不应互相污染授权状态；
3. 工具结果、审计、事件中的权限来源必须一致；
4. 不能因为没有 `approved_actions` 就再次要求用户批准 bypass 普通动作；
5. 审批卡只对真正需要人工决策的动作出现。

#### E. 运行恢复

必须验证以下入口都保留 `bypass`：

- 新建任务；
- 新建线程；
- `/start`；
- 旧 `/run` 兼容入口；
- worker claim；
- API 重启恢复；
- checkpoint resume；
- 审批后 resume；
- 团队成员子任务；
- subagent；
- 自动触发器；
- 桌面壳重新启动后接管。

如果恢复 payload 中没有模式，必须明确记录 `permission_mode_missing`，不能静默回退后让用户误以为仍处于完全访问。

### 4.7 权限测试矩阵

新增或补齐以下测试。测试名称可以不同，但语义必须覆盖。

| 场景 | 期望 |
|---|---|
| bypass + `read_file` | allow，无审批 |
| bypass + `write_file` 工作区内 | allow，无审批 |
| bypass + `edit_file` 工作区内 | allow，无审批 |
| bypass + `apply_patch` 工作区内 | allow，无审批 |
| bypass + `run_shell` 普通命令 | allow，无审批 |
| bypass + `run_tests` | allow，无审批 |
| bypass + `git status` | allow，无审批 |
| bypass + `git commit` | allow，无审批，除非用户 deny |
| bypass + `pip install` | allow，无重复审批 |
| bypass + `npm install` | allow，无重复审批 |
| bypass + 普通高风险但可回滚命令 | allow，无审批 |
| bypass + 工作区外只读 | allow或按现有明确策略执行 |
| bypass + 工作区外写入 | ask，原因必须是 `scope:outside_write` |
| bypass + `git push --force` | ask 或 deny，绝不能自动执行 |
| bypass + `git reset --hard` | ask 或 deny，绝不能自动执行 |
| bypass + 删除根目录 | deny |
| bypass + 系统账户/注册表/磁盘命令 | deny |
| bypass + 用户 deny 规则 | deny |
| bypass + API 重启恢复 | 仍然 allow 普通动作 |
| bypass + worker 恢复 | 仍然 allow 普通动作 |
| bypass + 子代理 | 子代理继承父权限，不能偷偷降级或放宽 |

### 4.8 必须新增的端到端回归

准备一个真实任务序列：

```text
1. 选择完全访问
2. 读取 5 个文件
3. 编辑 5 个文件
4. 执行 5 条普通命令
5. 运行测试
6. 修复一个失败
7. 再次运行测试
8. 生成交付摘要
```

验收：

- `approval.required` 数量为 0；
- `authorization.decided` 每条都有 `rule=mode:bypass`；
- 没有伪造 `action:approved`；
- 没有重复执行同一个 run；
- 任务最终状态和交付事实一致；
- 时间线能说明“完全访问自动放行”，而不是显示成“用户逐条批准”。

另准备一个包含不可逆动作的任务：

```text
普通编辑 → 普通测试 → git push --force
```

验收：前两类自动执行，最后一条必须单独出现审批或拒绝，不能因为 bypass 直接执行。

---

## 5. P0：任务状态和审批状态收口

## 5A. P0：修复截图暴露的“执行中状态不可信”问题

### 5A.1 现场记录

截图显示的任务是：

```text
给我写一份北邮国美的调研报告，要有详细的数据支撑……
```

当时界面同时出现了以下信息：

- 计划显示 `0 / 4`；
- 当前状态显示“正在做”；
- 已看 2 个、已跑 3 条命令、1 条失败；
- 工具列表中出现一条红色失败的 `run_shell`；
- 失败命令类似：`py -3 -c "import pptx; print(...)"`；
- 下方又显示“实时事件流中断，正在重建”；
- 右侧产物面板显示“还没有产物”；
- 输入框仍然允许插话，但用户不清楚插话会进入当前任务、开启新轮次，还是被丢弃；
- 右下角提示是英文的“Verifying bypass mode behavior and state persistence”，与当前中文任务体验不一致。

这不是一个单独的视觉问题，而是同一事实在不同组件中被解释成了不同状态：

```text
工具失败        = 已经发生了错误
任务状态        = 仍显示正在做
实时连接        = 已断开并正在重建
产物面板        = 没有产物
输入框          = 看起来仍可继续控制
```

用户无法判断：

1. 任务到底还在运行，还是已经失败；
2. 失败命令是否会自动重试；
3. 当前重连是前端断流，还是后端任务也停止；
4. 右侧没有产物是正常的中间态，还是任务没有写入成功；
5. 现在插话是否会改变当前任务；
6. `py -3` 失败是项目缺依赖，还是命令解释器不可用；
7. 等待是否有意义，还是应该手动重试。

### 5A.2 这个问题为什么不能接受

Agent 工作台最重要的不是“每一刻都漂亮”，而是用户随时知道系统正在做什么、哪里出错、下一步会发生什么。

当前截图中的组合会造成三类严重误判：

#### 误判一：错误被“正在做”覆盖

工具已经失败，但任务主状态仍然只显示“正在做”。如果失败没有转换成明确的 `tool_failed`、`repairing` 或 `waiting_user` 状态，用户会以为系统已经消化了错误。

#### 误判二：断流和任务状态混为一谈

“实时事件流中断，正在重建”只说明前端事件连接断开，不等于后端任务失败；但界面没有把这两件事分开显示。

必须同时显示两个维度：

```text
任务状态：运行中 / 修复中 / 等待审批 / 失败 / 已完成
连接状态：已连接 / 重连中 / 已断开 / 已恢复
```

不能用一个“正在做”同时覆盖这两个状态。

#### 误判三：没有产物没有解释

任务尚未到交付阶段时，右侧“还没有产物”可能是正常的；但如果已经出现工具失败或连接中断，空态必须说明原因和下一步，而不是只显示一个静态空白卡片。

### 5A.3 正确的任务状态模型

任务主状态、当前阶段和连接状态必须分开。

#### 任务主状态

```text
queued
running
repairing
waiting_approval
waiting_user
paused
failed
cancelled
completed
```

#### 连接状态

```text
connected
reconnecting
recovered
disconnected
```

#### 当前阶段

```text
planning
reading
executing
validating
repairing
reviewing
delivering
finishing
```

前端显示必须是组合结果，例如：

| 任务状态 | 连接状态 | 用户看到的状态 |
|---|---|---|
| running | connected | 正在执行：读取资料 |
| repairing | connected | 正在修复：上一条命令失败 |
| running | reconnecting | 任务仍在后台执行，实时流重连中 |
| failed | reconnecting | 任务已失败，正在补齐最后事件 |
| waiting_approval | connected | 等待你批准下一步操作 |
| running | disconnected | 后台状态未知，正在尝试恢复 |
| completed | reconnecting | 已完成，正在同步最终结果 |

### 5A.4 工具失败必须进入可解释的修复路径

截图中的命令失败不能只显示红点和“失败”。工具完成事件至少要包含：

```json
{
  "tool": "run_shell",
  "status": "failed",
  "exit_code": 1,
  "failure_kind": "missing_runtime",
  "command_display": "py -3 -c ...",
  "stderr": "...",
  "retryable": true,
  "next_action": "resolve_python_runtime",
  "attempt": 1
}
```

前端至少要显示：

- 哪条命令失败；
- 失败是命令返回非零、超时、权限拒绝、运行时缺失、网络失败还是参数错误；
- 系统会不会自动修复；
- 当前是第几次尝试；
- 下一步是自动换解释器、重新执行、请求用户，还是终止任务。

### 5A.5 Windows Python 解释器问题

截图中的 `py -3` 不是一个可靠的项目运行时入口。

当前项目文档已经明确：Windows 本机可能没有 `python` 在 PATH，源码模式应使用项目 `.venv` 或固定的 Node/uv 运行时路径。Agent 不应该凭模型习惯随意生成 `py -3`，然后把命令失败交给用户承担。

#### 目标行为

在 Agent 运行前建立运行时能力清单：

```json
{
  "python": {
    "available": true,
    "executable": "E:/projects/kbgai/kbgai/services/api/.venv/Scripts/python.exe",
    "version": "3.12.x",
    "source": "project_venv"
  },
  "node": {
    "available": true,
    "executable": "E:/env/node/node-v24.20.0-win-x64/node.exe",
    "source": "configured_runtime"
  },
  "uv": {
    "available": true,
    "executable": "...",
    "source": "configured_runtime"
  }
}
```

#### 命令生成原则

1. Agent 优先使用能力清单中的绝对解释器；
2. 不直接假设 `py -3`、`python`、`node` 一定在 PATH；
3. `run_tests` 根据项目配置选择解释器，不由模型自由猜测；
4. `python -c`、`py -3 -c`、`uv run python -c` 要统一到同一运行时解析器；
5. 如果缺少 `python-pptx`，应返回结构化的 `missing_dependency`，而不是只显示 shell 失败；
6. 如果解释器不存在，应先尝试项目已配置的备用解释器；
7. 备用解释器也不存在时，才进入“需要用户处理”的状态。

#### 不能做的修复

不能简单把 `py` 加到 PATH，也不能让 Agent 盲目执行安装命令。必须先确认：

- 当前执行后端是宿主、受限令牌、AppContainer 还是 Docker；
- 当前运行时路径是否在允许范围；
- 依赖安装是否会修改工作区外目录；
- 当前权限模式是否允许安装；
- 安装后如何验证真正导入成功。

### 5A.6 实时事件流重连

事件流中断时，前端必须使用最后一个已确认的事件序号继续读取：

```text
lastSeq = 42
↓
SSE 断开
↓
显示：后台任务仍在运行，实时流重连中
↓
GET/SSE after_seq=42
↓
恢复事件 43...
↓
去重并继续渲染
```

要求：

1. 不能把事件列表清空后重新猜状态；
2. 不能把重连中的任务显示成全新的任务；
3. 不能重复显示工具开始和完成事件；
4. 不能因为前端断流就把后端任务标记为失败；
5. 重连成功后必须显示“实时流已恢复”；
6. 重连失败超过阈值后必须显示“后台状态未知”，而不是继续显示“正在做”；
7. 最终必须通过任务详情接口补齐主状态、验证状态和产物状态。

后端应提供一个可靠的任务快照接口：

```json
{
  "task_status": "repairing",
  "stage": "executing",
  "connection_independent": true,
  "last_event_seq": 57,
  "last_event_at": "...",
  "active_tool": "run_shell",
  "active_tool_status": "failed",
  "retry": {
    "attempt": 2,
    "max": 3,
    "next": "resolve_python_runtime"
  },
  "artifacts": [],
  "artifact_state": "not_created_yet"
}
```

### 5A.7 输入框在执行中的语义

截图中执行任务时仍然可以输入“插一句话调整方向”。这是可以保留的能力，但必须把它做成显式的 steering 状态机。

输入框在任务运行时必须明确显示：

```text
这是对当前任务的插话，不会新建任务
```

发送后显示：

```text
已排队等待 Agent 处理
已注入当前回合
已在下一回合生效
当前阶段不接受插话
插话被拒绝：任务已经结束
```

必须有独立事件：

```text
steer.submitted
steer.queued
steer.applied
steer.rejected
```

不能让用户输入一段话后没有任何回执，也不能把它静默当成下一轮普通用户消息。

### 5A.8 产物面板的正确空态

右侧“还没有产物”要根据任务阶段显示不同解释：

| 条件 | 正确文案 |
|---|---|
| 任务尚未写文件 | 尚未生成产物，当前正在读取和分析 |
| 已计划但未执行 | 已生成计划，执行后产物会显示在这里 |
| 工具失败且正在修复 | 暂无产物，系统正在修复上一条失败操作 |
| 流断开但后端运行中 | 暂无最新产物，正在同步后台任务 |
| 任务失败 | 本次未生成产物，查看失败原因 |
| 任务完成且确实没有文件 | 本次任务没有生成文件 |
| 产物已生成但事件未同步 | 已检测到产物，正在补齐展示信息 |

产物面板不能只依赖实时流事件。任务完成、重连、打开历史任务时，必须从：

```text
task.closure
delivery.recorded
file_changes
changed_paths
snapshot diff
```

统一重建产物列表。

### 5A.9 英文调试提示不能直接出现在中文产品界面

截图右下角出现：

```text
Verifying bypass mode behavior and state persistence
```

这说明测试/调试状态、后台任务标题或开发提示可能直接进入了用户可见 toast。

要求：

1. 所有用户可见文案必须经过统一本地化层；
2. 调试任务名不能直接当 toast 文案；
3. 后台验证任务要区分 `internal_label` 和 `display_title`；
4. 中文界面禁止出现未翻译的内部验证描述；
5. 生产构建不得暴露开发用 bypass 验证提示；
6. 前端测试增加英文泄漏扫描，至少覆盖 toast、任务卡、状态条、空态和错误提示。

### 5A.10 这个截图问题的验收标准

必须增加一个浏览器端到端场景：

1. 创建一个需要读取 docx、生成 pptx 的任务；
2. 让 Python 解释器路径故意不包含 `py` launcher；
3. 让第一条 `py -3` 形状失败；
4. 后端返回 `missing_runtime`；
5. Agent 自动改用项目绝对 Python 解释器；
6. 若仍缺 `pptx`，进入结构化依赖修复路径；
7. 人为断开 SSE；
8. 页面显示“任务仍在后台执行，实时流重连中”；
9. 恢复 SSE 后按 `after_seq` 补齐，不重复事件；
10. 任务失败时不再显示“正在做”；
11. 任务未生成产物时，右侧显示带阶段和原因的空态；
12. 运行中插话后显示 submitted/queued/applied 事件；
13. 所有用户可见文案为中文；
14. 最终交付或失败状态与后端快照一致。

### 5A.11 需要新增的测试文件方向

后端：

- `test_runtime_capabilities.py`
- `test_command_runtime_resolution.py`
- `test_task_snapshot_during_reconnect.py`
- `test_steer_events.py`
- `test_artifact_empty_state_facts.py`
- `test_tool_failure_classification.py`

前端：

- `stream-state.test.ts`
- `task-live-status.test.ts`
- `artifact-empty-state.test.ts`
- `steer-status.test.ts`
- `runtime-error-copy.test.ts`
- `no-debug-english-leak.test.ts`

端到端：

- `acceptance/fixtures/runtime-failure-reconnect.json`
- `scripts/acceptance.py` 增加断流、工具失败、产物空态和插话步骤；
- 浏览器验收必须检查 `pageerror`、重复事件、任务终态和右栏产物状态。

### 5.1 统一任务状态

固定状态：

```text
queued
running
waiting_approval
paused
failed
cancelled
completed
```

每个状态必须定义：

- 允许进入的前置状态；
- 允许离开的目标状态；
- 是否可恢复；
- 是否需要事件；
- 是否能被另一个 worker claim；
- 是否可以重复提交；
- 前端显示文案和颜色。

禁止由不同模块各自判断“算不算完成”。

### 5.2 审批状态

审批必须区分：

```text
required
approved
denied
expired
superseded
not_required
```

`not_required` 与“已批准”不能混用。

完全访问自动放行时：

- 记录 authorization decision；
- 不创建审批卡；
- 不写人手批准记录；
- 允许前端展示“完全访问自动放行”；
- 仍记录资源、工具、参数摘要和权限来源。

### 5.3 审批幂等

审批身份至少由以下组成：

```text
approval_id
tool_call_id
tool_name
arguments_hash
resources
```

重复点击、重复提交、恢复后再次提交都必须幂等。

---

## 6. P1：AgentRuntime 和执行链路收口

### 6.1 目标

不要继续简单地把函数从 `graph.py` 搬到更多文件，而要把职责拆成稳定服务：

```text
RunService
  创建、claim、lease、暂停、恢复、完成

AgentSessionService
  历史、上下文、checkpoint、prompt、model turn

ToolExecutionService
  工具选择、参数、权限、执行、结果、事件

ValidationService
  测试、浏览器检查、目标检查、修复门

DeliveryService
  changed_paths、evidence、closure、delivery facts
```

### 6.2 依赖规则

- `routes` 不直接拼 Agent 内部状态；
- `worker` 不直接调用图节点私有函数；
- `ToolGateway` 不负责交付文本生成；
- `PermissionPolicy` 不负责 UI 文案；
- `SafetyPolicy` 不负责审批持久化；
- `Verifier` 不读取前端状态；
- 前端不根据事件文案猜状态；
- 事件 payload 使用稳定字段，不把内部对象直接序列化给前端。

### 6.3 兼容导入处理

当前大量旧导入路径通过转发保持兼容。v6 可以保留兼容层，但必须：

1. 标明 deprecated；
2. 新代码不再依赖旧路径；
3. 加一条源码门禁，禁止新增旧路径 import；
4. 在 v7 删除兼容层前先统计调用方。

---

## 7. P1：前后端事件和 API 契约

当前前端 `web/src/components/tasks/api.ts` 过大，承担了大量字段兼容和事实解释。

### 7.1 目标

把事件分成以下稳定类别：

```text
task.lifecycle
run.lifecycle
authorization.decided
approval.required
approval.decided
tool.started
tool.completed
validation.completed
delivery.recorded
worker.health
context.compacted
```

每类事件使用版本字段：

```json
{
  "type": "authorization.decided",
  "schema_version": 1,
  "seq": 123,
  "run_id": "...",
  "payload": {}
}
```

### 7.2 前端原则

- `null` 不当作 `0`；
- 缺字段不冒充成功；
- `skipped` 不显示为 `passed`；
- 未知状态不显示为完成；
- 后端事实字段和中文展示文案分离；
- 页面只消费 adapter，不直接读原始事件深层字段。

### 7.3 自动契约检查

建议增加：

- OpenAPI → TypeScript 类型生成；
- 事件 fixture 版本校验；
- 后端事件枚举与前端翻译表双向对账；
- 每次新增后端事件必须有前端展示策略；
- 每次删除事件必须保留老任务兼容测试。

---

## 8. P1：生命周期、恢复和错误可观测性

当前 `app.py` 的启动流程包含恢复、迁移兼容、供应商种子、上传清理、沙箱探测、后台 supervisor、stream supervisor 等多个后台任务。

### 8.1 不再静默吞异常

将：

```python
except Exception:
    pass
```

改为：

```python
except Exception as exc:
    log.exception("startup recovery failed", extra={"operation": "..."})
```

非关键操作可以继续启动，但必须：

- 记录结构化错误；
- 维护失败计数；
- 暴露最后成功时间；
- 在 `/health` 或 `/api/v1/maintenance` 显示 degraded；
- 明确告诉用户哪些能力暂时不可用。

### 8.2 必须能回答的问题

系统出现任务不动时，监控页必须直接回答：

- run 是否存在；
- task 是否存在；
- 是否被 worker claim；
- lease 是否过期；
- 是否在审批等待；
- 最近一次模型调用何时结束；
- 最近一次工具调用何时结束；
- 是否有 checkpoint；
- 是否有待恢复事件；
- 当前权限档位是什么；
- 当前沙箱后端是什么；
- 是否因为边界、模型、数据库或用户动作而停止。

---

## 9. P1：沙箱和安全边界

当前沙箱实现是项目的重要竞争力，但必须把能力边界和产品权限边界分开。

### 9.1 不变量

- 内置禁止项不能被 bypass 覆盖；
- 不可逆动作不能因 bypass 自动执行；
- 没有容器时不能虚假宣称完整隔离；
- `filesystem_enforced` / `network_enforced` 必须来自行为探针证据；
- 工作区外写入必须有独立资源和独立事件；
- host bypass 必须逐次记录，不能因为普通完全访问自动打开；
- 子代理不能得到比父任务更宽的权限。

### 9.2 沙箱矩阵

至少保留以下测试矩阵：

| 后端 | 文件边界 | 网络边界 | 进程树 | 内存/PID | IO/磁盘 |
|---|---|---|---|---|---|
| Docker | 容器挂载 | 可配置 | 容器回收 | cgroup | 受策略控制 |
| Local + Job | 不保证 | 不保证 | Job | Job | Job |
| Restricted Token | NTFS 真实拒绝 | 不保证 | Job | Job | Job |
| AppContainer | 内核拒绝 | 内核拒绝 | Job | Job | Job/VHDX |

界面、证据包和日志必须使用同一份结构化事实。

---

## 10. P1：评测、质量和发布基线

当前测试很多，但验证证据分散在日志、交接单和评测产物中。v6 建立唯一发布门禁。

### 10.1 Release baseline

每个版本至少记录：

```text
backend unit/integration
frontend tests
frontend typecheck
frontend lint
frontend build
desktop tests
cli tests
API smoke
browser journey
database migration roundtrip
sandbox matrix
real-model eval
token/cost ledger
```

### 10.2 当前已验证的本轮结果

- 版本检查：通过；
- CLI：6/6 通过；
- 桌面端：104/104 通过；
- 前端：498/498 通过；
- 工作区：干净；
- 后端完整套件：本轮未重新执行，最近历史记录为 5176 passed，另有平台相关跳过项。

文档中不得把历史记录写成本轮实时结果。

### 10.3 质量指标

后续每轮至少记录：

- 任务完成率；
- 首次有效工具调用耗时；
- 平均模型轮数；
- 平均 token；
- 自动修复轮数；
- 审批次数；
- 假成功数量；
- 未验证交付数量；
- 崩溃恢复成功率；
- 重复执行数量；
- 沙箱边界误报/漏报数量。

---

## 11. 分阶段实施顺序

### Phase 0：建立基线

目标：不改产品行为，确认当前状态。

任务：

1. 运行版本检查；
2. 运行前端测试、类型检查、lint、build；
3. 运行 CLI 和桌面端测试；
4. 运行后端分段测试；
5. 记录浏览器相关跳过和失败；
6. 建立当前 release baseline 文档。

完成标准：任何后续改动都能知道是回归还是既有环境问题。

### Phase 1：修复完全访问

目标：普通允许边界内的动作不再反复确认。

任务：

1. 画出 `SafetyPolicy → authorization → PermissionPolicy → ToolGateway` 的真实调用图；
2. 增加 bypass 权限决策测试矩阵；
3. 修正 bypass 的决策优先级；
4. 检查所有新建、恢复、worker、subagent 入口的权限快照；
5. 增加 20 次连续工具调用 E2E；
6. 增加不可逆动作反例测试；
7. 更新权限事件和前端时间线文案；
8. 更新设置页文案，明确“工作区内完全访问”和“宿主机越界授权”的区别；
9. 同步修复任务执行状态、工具失败、SSE 重连、插话和产物空态；
10. 增加 Windows 运行时能力探测，禁止 Agent 默认猜测 `py -3`；
11. 增加“命令失败 → 自动换解释器/修复依赖 → 继续执行”的真实验收场景。

完成标准：普通任务 0 张审批卡；不可逆动作仍然受保护；工具失败、断流和产物状态不会互相遮蔽；运行时缺失可以被结构化识别和修复。

### Phase 2：状态机和事件契约

目标：统一任务、run、审批、交付状态。

任务：

1. 固化状态转移表；
2. 给事件增加 schema version；
3. 统一审批 identity；
4. 统一终态判断；
5. 前端按 adapter 消费事件；
6. 增加恢复和幂等测试。

### Phase 3：执行服务拆分

目标：降低 `AgentRuntime` 和 `tasks.py` 的职责密度。

任务：

1. 抽出 RunService；
2. 抽出 ToolExecutionService；
3. 抽出 ValidationService；
4. 抽出 DeliveryService；
5. 旧入口保留兼容转发；
6. 禁止新代码继续依赖兼容层。

### Phase 4：故障演练和发布门禁

目标：验证系统在真实失败下不会撒谎或重复执行。

任务：

1. worker 崩溃；
2. API 重启；
3. 数据库断连；
4. 流式工具参数截断；
5. 审批重复点击；
6. 文件落盘后事件丢失；
7. 沙箱探测失败；
8. 浏览器进程残留；
9. release baseline 自动化。

---

## 12. Claude 执行规则

Claude 接手后必须遵守：

1. 先读本文件、`AGENTS.md`、`README.md`、`ops/STATUS.md` 和相关交接单；
2. 先做 Phase 0 基线，不要直接改权限；
3. 改动前先写定向测试，再改实现；
4. 每次只改一个阶段，禁止同时重构权限、worker、前端和沙箱；
5. 不要通过删除审批、删除 safety gate 或扩大 allowlist 来“修复”完全访问；
6. 每个 allow/ask/deny 都必须能说明来源；
7. 每个权限决策都必须携带资源摘要；
8. 不得把自动放行记录成用户批准；
9. 不得用修改中文文案掩盖后端仍然 ASK；
10. 最后一次代码修改后，必须重新运行覆盖该修改的测试；
11. 如果完整测试无法运行，必须记录原因和实际运行的替代命令；
12. 每个阶段完成后更新本文件的进度和验收结果。

### Claude 每轮交付格式

```text
本轮目标：

修改文件：

行为变化：

权限/安全影响：

测试命令：

测试结果：

未运行的检查及原因：

剩余风险：

下一步：
```

---

## 13. v6 完成验收标准

### 产品体验

- 用户选择完全访问后，工作区内普通任务不再逐次弹审批；
- 连续读、写、执行、测试、修复都能自动完成；
- 不同工具之间不会因为工具名不同而重复确认；
- API 重启或 worker 接管后，权限模式不丢失；
- 前端只显示真正需要用户决策的审批卡。

### 安全

- 不可逆操作仍然逐次确认或直接拒绝；
- 内置禁止项不可被 bypass 覆盖；
- 工作区外写入仍有独立边界；
- host bypass 不会由普通完全访问隐式打开；
- 子代理不能扩大权限；
- 自动放行和人工批准在审计中可区分。

### 可靠性

- 重复点击不会重复执行；
- worker 崩溃不会造成重复执行；
- 审批后重启可以恢复；
- 任务状态、事件、交付事实一致；
- 模型失败不会被写成成功；
- 校验跳过不会被写成通过。

### 工程质量

- 权限专项测试全部通过；
- 前端、CLI、桌面端测试全部通过；
- 后端全量测试有新的实际记录；
- 版本检查通过；
- 构建和打包验证通过；
- release baseline 可重复执行；
- 没有新增静默异常和无解释的兼容分支。

---

## 14. 最终建议

v6 不建议继续扩展新的 Agent 能力、连接器或页面。先完成：

```text
完全访问修复
→ 任务/审批状态机收口
→ 事件契约固定
→ Runtime/ToolGateway 边界治理
→ 故障演练
→ 发布基线
```

完成这五步后，项目才适合继续增加更多模型、更多工具和更多自动化场景。否则每增加一个功能，都会继续扩大权限分支、恢复分支和前端兼容分支，最终让“能运行”变成“没人敢改”。

---

## 15. 执行进度

### 2026-11-30 Phase 0 基线

基线提交：`0ed42c6`（Phase 0 开始前 HEAD）。本轮实际执行：

| 检查 | 结果 |
|---|---|
| 版本一致性 | 通过，0.11.2 |
| CLI 测试 | 6/6 passed |
| 桌面端测试 | 104/104 passed |
| 前端单测 | 499 passed（改动前）；随后 498 passed（权限文案合并 1 条用例后） |
| 前端类型检查 | 通过 |
| 前端 lint | 基线红：`bot-app.tsx:483`（`set-state-in-effect`）、`panel.tsx:686`（`<img>` warning）；已在 `a8d4bd4` 修复，现为 0 |
| 前端生产构建 | 通过，17/32 页面注入严格 CSP |
| API 健康 | `GET /api/v1/health` → 200，`database=connected` |
| 后端全量 | **未完成**：分段执行到 A 组 46% 时主动停止（单组预计 25 分钟以上、机器可用内存约 2.2GB）。A 组已跑部分 0 失败，但这不构成全量基线；历史 5176 passed 不作为本轮结果。 |

### 2026-11-30 Phase 1 第一刀：完全访问最小放开

已按用户确认的口径落地：

- 完全访问下，纯装依赖命令（pip / npm / pnpm / yarn / bun / uv / poetry / pipenv）
  直接按 `mode:bypass` 执行，不写 `approved_actions`，不伪造人手批准；
- 删除、`git push`、部署、数据库迁移、不可逆命令、工作区外写/删仍逐条确认；
- 复合命令按最危险动作归类：`pip install … && git push` 不会因为前半段是装依赖而自动放行；
- 审批矩阵的 `DENY` 不再被 bypass 吞掉；
- 更新 `AGENTS.md` 内核红线、`docs/agent/services-api.md`、输入框权限文案。

验证：权限/沙箱/审批/子代理相关 31 个测试文件 **825 passed / 14 skipped**；新增
`test_bypass_matrix_v6.py` 覆盖 20 次连续工具调用无审批、复合命令防夹带、
不可逆/内置禁止/越界/矩阵 DENY。后端全量仍未重跑，原因同上。

### 尚未完成（Phase 1 剩余）

- 所有新建 / 恢复 / worker / checkpoint / 子代理入口的 bypass 快照逐一验证；
- 真实模型任务的 20 次连续工具调用 E2E（当前为网关层 20 次）；
- 工具失败结构化字段（`failure_kind` / `retryable` / `next_action` / `attempt`）；
- 任务状态与连接状态分维展示、SSE 重连文案、产物空态；
- Windows 运行时能力清单与 `py -3` 自动换解释器/依赖修复路径；
- 后端全量回归与 release baseline 自动门禁。

### 2026-11-30 产物预览 Phase A：能力探测与数据契约

按 §7.8 Phase A 落地：

- 新增 `services/artifact_preview.py`：`PreviewResult` / `PreviewWarning` /
  `PreviewPage` / `RendererCapability` / `BuiltPreview`，以及文件 sha256、MIME、
  模式、保真度、警告、原文件下载 URL。
- `/projects/{id}/file` 现在始终返回 `preview_result`；Office 文本抽取改名为
  `extract_structured_preview`，模式为 `structured_preview`，带
  `layout_not_preserved` 警告，绝不声称原版式。
- 图片 → `native_render`（原图，exact）；PDF/SVG/未知二进制 → `download_only`
  并说明原因；HTML → `structured_preview` 且标注脚本/相对资源不加载。
- 新增 `GET /projects/{id}/artifact-preview/capabilities`，返回渲染器探测结果。
- 前端 `FilePreview` 按四种 mode 分流：内容预览显式标注“版式有限”，只读下载
  分支提供原文件下载；图片预览补下载按钮；SVG 不再当普通图片内联。
- 本机渲染器探测：structured / image 可用；libreoffice、office_com、pdfjs
  均不可用（后两者 Phase B 接入）。因此本轮不提供页面截图，Phase B 需要先
  安装或接入渲染器。

验证：预览/文件/项目相关 **114 passed**；前端 **503 passed**，tsc/lint/build
通过。新增 `test_artifact_preview_v6.py` 覆盖 sha256 不变、Office 不冒充原版式、
PDF/SVG/未知二进制降级、渲染器能力不假绿。真实产物复验：DOCX 73 段 / 9 表 /
9006 字符，PPTX 14 页 / 5240 字符，均返回 `structured_preview` + `limited` +
`layout_not_preserved`，没有伪造页面。

### 2026-11-30 产物预览 Phase B：PPTX → PDF → PDF.js

已按用户确认的“Office COM + PDF.js”方案落地：

- 新增 `services/artifact_render.py`：Windows PowerPoint COM 只读打开、强制禁用宏、
  无窗口导出 PDF；独立 PowerShell 子进程，120 秒超时后按 PID 杀整棵进程树；
  最大文件 200MB、最大 200 页；失败分类（`render_timeout` / `render_failed` /
  `pdf_invalid` / `too_many_pages`）。
- 新增 `services/renderers/office_powerpoint.ps1`：`ppSaveAsPDF`；脚本保持纯 ASCII，
  避免 PowerShell 5.1 按 ANSI 读取 UTF-8 中文注释时截断脚本。
- `artifact_preview.py` 增加页面缓存：键 = `sha256 + renderer + renderer_version +
  options`，目录在 `data/preview-cache/`（可用 `BLANK_PREVIEW_CACHE_DIR` 覆盖），
  TTL 7 天、最多 64 条；`_tmp` 残留 1 小时后清理；清理只动缓存，不动用户产物。
- 新增接口：
  - `GET /projects/{id}/artifact-preview?path=...`：PPTX/PPT 返回
    `converted_render`，失败降级为结构化预览 + 可读 warning；
  - `GET /projects/{id}/artifact-preview/{preview_id}/document.pdf`：
    项目鉴权 + 十六进制 preview_id 校验，按项目隔离缓存。
- PDF 原生文件改为 `native_render`（PDF.js 原页），不再只给下载。
- 前端新增 `pdf-view.tsx`：PDF.js 逐页 canvas 渲染、缩略图、页码、上一页/下一页、
  缩放、适应宽度、重试、原文件下载；`pdfjs-dist` 依赖与 worker 由
  `scripts/prepare-pdfjs.mjs` 复制到 `public/`，桌面静态导出也包含 worker。
- 文件面板打开 PPTX 时先显示内容预览，后台升级为转换渲染；失败保留内容预览并给原因。

真机验收（14 页 `北邮国昊调研报告.pptx`）：

- 接口返回 `converted_render` / `high` / `powerpoint_com`，**14 页**，960×540pt；
- PDF 511,904 字节，页数 14；原文件 sha256 预览前后不变；
- 浏览器打开该会话：显示“转换渲染 · 高保真”“渲染器：powerpoint_com”、
  `1 / 14`、15 个 canvas（14 缩略图 + 主页面）、下载按钮；console 0 错误；
- 截图：`data/phaseb-pptx-14p.png`。

验证：预览/鉴权/设置相关后端 **147 passed**；前端 **504 passed**，tsc/lint/build
通过；桌面静态导出包含 `pdf.worker.min.mjs`（1,271,915 字节）。

### 2026-11-30 预览布局细化 + PPT 生成模板

- 预览默认“适应宽度”；底部增加“适应宽度 / 适应高度 / 全屏”；右侧画布改为浅渐变；
  缩略图栏 64px 且可折叠；视觉预览顶栏为“文件名 + PowerPoint 高保真 + 下载”，
  警告收进 ⚠ 悬停提示。
- 新增 `office_pptx.py` 统一 PPT 模板：16:9；每页标题/副标题/主体（要点、2–4 个
  数据卡、表格、原生图表）/底部结论区/页脚；表格行高不再撑满整页，正文 17.5pt、
  表格 13pt、总结 14.5pt；卡片去阴影；图表统一配色并显示数据标签；要点在剩余区域
  垂直居中，避免全部挤在顶部。
- `doc_write` 描述与系统提示词同步要求优先传 `title/subtitle/bullets/cards/table/
  chart/summary/footer`，不要自己写 python-pptx 脚本。
- 补齐 `doc_read/doc_write` 的 registry deferred 登记与搜索别名（48d3251 遗留）。
- 更新 42d8d51 遗留的 SYSTEM_PROMPT 哈希与“coding 最大块”判据。

验证：办公/提示词组 **88 passed**；前端 **504 passed**、tsc/lint/build 通过；
浏览器缩略图 14→0→14、适应宽度/高度/全屏均在、console 0；样例 4 页 PPT 的封面/
数据卡+总结/表格/图表已导出 PNG 目检。

### 2026-11-30 产物预览 Phase C：DOCX/XLSX 页面渲染

- `artifact_render.py` 从 PowerPoint 专用扩展为通用 Office 渲染器：
  `powerpoint_com` / `word_com` / `excel_com`，统一只读、禁用宏、无窗口、
  120 秒超时、200MB/200 页上限和失败分类。
- 新增 `office_word.ps1`（Word `SaveAs2` → PDF）与 `office_excel.ps1`
  （Excel `ExportAsFixedFormat` → PDF）；脚本纯 ASCII，退出后按启动前 PID
  快照清掉本次新起的 Word/Excel 进程，不碰用户已开的 Office。
- 缓存键按 renderer 分开；Word/Excel/PPT 的同名/同哈希文件不会互相命中。
- `/artifact-preview` 对 `.docx/.doc/.xlsx/.xls/.pptx/.ppt` 统一走对应 COM；
  渲染器缺失时仍退回结构化预览 + 下载。PDF.js 查看器与缩略图复用 Phase B。
- 前端打开 DOCX/XLSX 时先显示内容预览，后台升级为页面预览；顶栏徽标区分
  `Word 高保真` / `Excel 高保真`。
- 渲染器能力接口拆成 `powerpoint_com` / `word_com` / `excel_com`。

真机验收：

- DOCX：8 页、A4 595×842pt，PDF 310,892 字节；原文件 sha256 不变；
- XLSX：多工作表 + 冻结窗格 + 合并单元格 + 条件格式 + 原生图表，3 页，
  PDF 96,688 字节；临时项目已删除（204）；
- 两种导出后均无 WINWORD/EXCEL/POWERPNT 残留。
- 浏览器文件标签页验收：DOCX 显示 `Word 高保真` / `1 / 8` / 9 canvas；
  XLSX 显示 `Excel 高保真` / `1 / 3` / 4 canvas（含图表）。验收中发现文件标签页
  未传 `projectId`，已修复并复验；截图 `data/phasec-docx-8p.png`、
  `data/phasec-xlsx-3p.png`。

验证：预览/Office 相关 **31 passed**；前端 **504 passed**、tsc/lint/build 通过；
桌面导出含 PDF.js worker。

### 2026-11-30 产物预览 Phase D：HTML 资源包、ZIP 与能力门禁

- HTML 预览改为安全资源包：
  - 本地 CSS 内联进 `<style>`，CSS `url()` 里的本地位图转 data URI；
  - `<img src>` 本地位图内联，外部 URL、绝对路径、`..` 越界路径全部移除；
  - `<script>`、`<iframe>`、`<object>`、`<embed>`、`<base>`、`on*` 事件属性、
    `srcset` 全部剥离；SVG/字体等非位图资源不内联；
  - 注入 `default-src 'none'` CSP；资源单文件 1MB、总量 6MB、最多 40 个。
- ZIP 预览只列目录、不解压：标记路径穿越、解压炸弹（总量/压缩比）、条目截断；
  坏包降级下载。
- 旧 Office（.doc/.xls/.ppt）走对应 Office COM 页面渲染；前端会从 download_only
  后台升级为页面预览，失败保留原回退。
- ODS/ODT/ODP 明确提示需要 LibreOffice，当前不假装能渲染。
- CI 新增 Windows job `preview-renderers`：逐项打印渲染器可用性/原因，并跑
  HTML/ZIP/Office 安全降级测试；没有 Office 的 runner 必须如实报不可用。

真机验收：临时项目里的 HTML（本地 CSS + 图片 + script + 外链图片）经 `/file`
返回打包 HTML：CSS/图片均 data URI、无 script、无外部 URL、CSP 存在；临时项目已删除。
浏览器文件标签页打开 HTML：iframe 正常显示，本地样式生效，脚本被剥离；
截图 `data/phase-d-html.png`。

验证：预览/Office/文件相关 **48 passed**；前端 **504 passed**、tsc/lint/build 通过；
桌面导出含 PDF.js worker；CI YAML 语法通过。

剩余（增强）：

- 页面 PNG 服务端生成（当前缩略图由前端 PDF.js 画，后端只提供 PDF）；
- Excel 打印区域/分页依赖文件自身页面设置，缺少打印区域时可能按默认纸张分页；
- HTML 打包目前只处理 CSS/位图，不处理 SVG 内联、字体、`srcset` 多倍图；
- ZIP 不提供解压后文件预览，只列目录。

## 7. P0/P1：全格式产物原版式预览（本次新增需求）

### 7.1 验收结论：当前 PPT “能读文字”，但没有真正预览格式

截图中右侧显示“PPT 演示文稿 · 14 页 · 文本预览，样式与图表已简化”，这不是生成的 PPT 没有格式，而是当前预览层主动把二进制 Office 文件抽成了 Markdown 文本。当前实现的行为是：

1. `services/api/.../office_preview.py` 使用 `python-docx`、`openpyxl`、`python-pptx` 抽取标题、段落、表格、工作表和幻灯片文字；
2. `/projects/{project_id}/file` 对 Office 文件返回 `preview: "office"` 和文本 `content`；
3. 前端 `file-preview.tsx` 只把这段内容当作文本展示；只有 DOCX 有一个有限的 HTML 版式分支；
4. PPT 的主题、母版、字体替换、背景、图表、SmartArt、组合形状、文本溢出、图片裁剪、动画和备注都没有按原文件渲染。

因此，不能继续把 `python-pptx` 重建 HTML 当作“原格式预览”。它最多只能做搜索和降级摘要。目标应改成：**优先用原生/专业渲染器把原文件渲染成 PDF 或页面图像，再在浏览器中展示；没有渲染器时明确提示并提供原文件下载，不能用看起来像原版的半成品误导用户。**

### 7.2 产品目标与边界

“不损格式”在本项目中定义为：预览页面来自原文件的真实排版渲染，文字、图片、表格、图表、页尺寸、分页、页面顺序和主要字体效果与打开原文件一致；预览不修改原始产物。不要承诺浏览器对 Office 动画、宏、外部链接、嵌入对象和交互行为 100% 可执行。

必须区分三个概念：

| 模式 | 目的 | 用户看到的内容 | 是否可称为原版式 |
|---|---|---|---|
| `native_render` | PowerPoint/Word/Excel 或同等级渲染器生成页面 | 页面级真实视觉结果 | 是 |
| `converted_render` | LibreOffice 等转换为 PDF，再用 PDF.js 展示 | 页面级视觉结果，可能有字体/兼容性差异 | 基本是，必须标注转换器 |
| `structured_preview` | 解析器抽取 Markdown/HTML/表格 | 可搜索的数据和文字 | 否，只能称“内容预览” |
| `download_only` | 任何渲染失败或格式未知 | 原始文件、大小、哈希、失败原因 | 不适用 |

渲染失败时的正确体验是“原格式预览暂不可用，下载原文件”，而不是继续显示一段没有版式的文字并让用户以为格式丢失。

### 7.3 格式能力矩阵

| 格式 | 首选预览 | 回退 | 禁止作为唯一预览 |
|---|---|---|---|
| PPTX/PPT | PowerPoint/LibreOffice → PDF → PDF.js 页面 | 页面 PNG、结构化文字 | 只用 `python-pptx` 拼 HTML |
| DOCX/DOC | Word/LibreOffice → PDF → PDF.js | 页面 PNG、结构化文字 | 只用段落和表格 HTML |
| XLSX/XLS/ODS | LibreOffice/Excel → PDF；另提供工作表数据视图 | 每个工作表截图、结构化表格 | 只显示单元格文本 |
| PDF | PDF.js 原页渲染，服务端可生成缩略图 | 页面 PNG | 抽取文字替代页面 |
| 图片（PNG/JPEG/GIF/WebP/SVG） | 原图安全展示、缩放、旋转、尺寸信息 | 下载原图 | OCR 文字替代图片 |
| HTML/HTM | 独立预览沙箱，打包相对资源 | 源码/下载 | 把所有 CSS、图片删掉后 `srcDoc` |
| Markdown/TXT/CSV/JSON/XML | 结构化文本查看器 | 原文下载 | — |
| ZIP/二进制/未知格式 | 文件信息、目录清单（安全时）、下载 | — | 伪造文本预览 |

第一阶段只要求 PPTX、DOCX、XLSX、PDF、图片可视预览；第二阶段补齐旧 Office、ODS、HTML 资源包和更多媒体格式。

### 7.4 推荐架构：Preview Broker，而不是在路由里继续堆解析分支

新增独立服务层 `ArtifactPreviewService`，由 API 路由只负责鉴权、路径校验和返回预览描述：

```text
原始文件
  -> capability detector（扩展名 + MIME + 魔数）
  -> renderer broker（受限子进程、超时、资源上限）
  -> preview artifact cache（按文件哈希/渲染器版本/参数缓存）
  -> PDF.js / image viewer / structured viewer
```

建议核心模型：

```text
PreviewResult {
  file_name, mime, size, sha256,
  mode: native_render | converted_render | structured_preview | download_only,
  renderer, renderer_version, fidelity: exact | high | limited,
  pages: [{index, width, height, asset_url, thumbnail_url}],
  text_layer_url?, structured_data_url?,
  warnings: [{code, message}],
  original_download_url
}
```

建议新接口：

```text
GET /api/v1/projects/{project_id}/artifact-preview?path=...
GET /api/v1/projects/{project_id}/artifact-preview/{preview_id}/pages/{page}.pdf
GET /api/v1/projects/{project_id}/artifact-preview/{preview_id}/pages/{page}.png
```

不要把完整 PDF 或大段 base64 直接塞进聊天 JSON。接口返回元数据和短期、鉴权的资源 URL；前端按页懒加载，避免 14 页以上的 PPT 一次性压垮聊天面板。

### 7.5 Windows 渲染器策略

实现一个 `RendererRegistry`，启动时探测能力并在设置/诊断页展示：

1. 首选 PowerPoint/Word/Excel COM（机器安装 Microsoft Office 时）：只读打开，禁用宏、外部链接、更新数据和警告弹窗，导出 PDF 后立即关闭文档和进程；
2. 通用首选 LibreOffice headless：独立临时目录、无用户配置目录、无网络、超时后杀掉整个进程树；
3. PDF.js 只负责浏览器展示，不负责 Office 转换；
4. 两种 Office 渲染器都不可用时，保留 `structured_preview` 和原文件下载，并显示缺失能力及安装建议。

COM 与 LibreOffice 都必须在 renderer worker 子进程中运行，不能在 FastAPI event loop 里直接调用。每个任务必须有：最大文件大小、最大页数、最大渲染时间、临时目录、进程树清理、失败分类和日志关联 ID。绝不运行宏，绝不执行文件内脚本，绝不自动访问外部 URL。

### 7.6 前端交互要求

文件面板改为“预览模式选择器”，不要再用一条模糊的“文本预览”文案：

- 默认打开 `native_render` / `converted_render` 的页面预览；
- 提供“内容/文字”标签，用于搜索、复制和辅助无障碍；
- 提供“原文件下载”按钮；
- 顶部显示“PowerPoint 原生渲染”或“LibreOffice 转换渲染”，若有差异显示黄色提示；
- 页码、缩略图、缩放、适应宽度、上一页/下一页必须支持；
- PPT 的动画、音频、视频、宏、外链等静态预览不支持时，明确列为 warning；
- 渲染失败显示失败原因、重试、下载原文件，不回退成“格式已被简化但看起来像正常预览”的单一文本；
- 预览加载期间显示页面骨架和进度，不阻塞聊天输入。

### 7.7 缓存、隔离与安全

缓存键至少包含 `sha256(file) + renderer + renderer_version + render_options`。原文件不变时直接复用页面产物；渲染器升级、字体包变化或参数变化时自动失效。缓存应放在项目工作区之外的受控目录，设置总容量和 TTL，清理时只删除缓存，不删除用户原文件。

所有路径必须继续经过 `resolve_inside`；禁止通过 `path` 读取工作区外文件。预览资源必须带项目鉴权，不能猜 URL。Office/HTML/PDF 内的脚本、宏、外链、表单提交和自动下载全部禁用；HTML 用独立 origin 或最严格的 sandbox；SVG 需要清洗脚本和外部引用后才可内联。压缩包先做解压炸弹检查，不自动解压到工作区。

### 7.8 开发拆分（交给 Claude 按顺序执行）

#### Phase A：能力探测与数据契约

- 增加 `PreviewResult`、`RendererCapability`、失败分类和 API schema；
- 将现有 Office 文本抽取改名为 `structured_preview`，保留搜索能力；
- 前端先支持四种 mode，不再把所有二进制都显示成同一个文本提示；
- 加入“原文件下载”和“转换器/保真度”字段。

#### Phase B：PDF/图片/PPTX 视觉预览

- 接入 PDF.js 页面渲染和缩略图；
- 接入 LibreOffice headless 的 PPTX → PDF；若安装 Office，再接 COM 原生导出；
- 记录页数、页面尺寸、渲染器、字体/动画 warning；
- 用现有 14 页 `北邮国美调研报告.pptx` 做真实回归：页面数量必须为 14，不能只验证文字存在。

#### Phase C：DOCX/XLSX 视觉预览

- DOCX 覆盖页眉页脚、分页、表格、图片、页边距和字体；
- XLSX 覆盖多工作表、合并单元格、冻结窗格、公式结果、条件格式、图表和打印区域；
- 结构化表格视图作为辅助，不代替页面预览。

#### Phase D：HTML、旧格式和发布门禁

- HTML 预览资源打包并隔离；
- 增加 DOC/XLS/PPT、ODS、SVG、ZIP 的能力说明；
- CI 在 Windows runner 检查渲染器可用性；没有渲染器时测试必须验证安全降级，不得假绿；
- 将渲染视觉回归加入 release baseline。

### 7.9 必须补齐的测试与验收标准

测试夹具不能只造一张“有一句标题”的 PPT。至少建立以下样本：16:9 和 4:3、主题和母版、不同字体、背景图、透明形状、文本框自动换行、表格、图片裁剪、折线/柱状图、组合形状、备注、超长文本和中文字符。

验收条件：

1. PPTX 页面数、宽高比和页面顺序与 PowerPoint 导出结果一致；
2. 页面视觉回归允许的差异有明确阈值，关键文字、图片、表格和图表不能缺失；
3. 原文件 SHA-256 在预览前后不变，预览过程不改工作区产物；
4. Office/HTML 内的宏、脚本、外链不会执行；
5. 渲染器不存在、文件损坏、超时、超大文件、字体缺失时均返回结构化失败并保留下载；
6. 前端不再把“文本与版式已简化”当作默认成功状态；成功必须有真实页面，失败必须可解释；
7. API、前端、桌面端和 Windows renderer worker 测试全部纳入 release gate。

### 7.10 给 Claude 的直接执行清单

请按 Phase A → B → C → D 实施，不要先继续扩展 `python-pptx` HTML 重建。每个阶段提交前必须提供：改动文件清单、运行命令、通过/失败测试数量、渲染器探测结果、示例产物页面截图或 PDF、已知保真度差异和回退行为。最终交付必须能回答四个问题：当前文件用什么渲染器预览、预览是否真实原版式、哪些效果不支持、用户如何拿到未修改的原文件。
