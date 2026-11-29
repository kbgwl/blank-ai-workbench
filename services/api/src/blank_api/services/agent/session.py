"""AgentSession：一次运行内的模型/工具/上下文会话。

从 graph.py 抽出；节点与图仍通过同名导入使用它。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from blank_api.limits import DEFAULT_MAX_STEPS, DEFAULT_TOKEN_BUDGET
from blank_api.services import metrics, plan_mode, shell_tasks
from blank_api.services.agent import governance, workflow as workflow_module
from blank_api.services.agent.chat_history import (
    _effort_keyword_text,
    _insert_handoff,
    attach_vision_images,
)
from blank_api.services.agent.context import (
    ContextCompactor,
    breakdown,
    build_summary_prompt,
    guardian_trail,
    load_summary_json,
    render_summary,
    replacement_record,
)
from blank_api.services.agent.live import OutputRelay
from blank_api.services.agent.model_helpers import (
    MAX_BUDGET_RECOVERIES,
    MAX_CONTINUATIONS,
    MAX_THINKING_NUDGES,
    MAX_TOOL_ARGS_SPLIT_RECOVERIES,
    RATE_LIMIT_RETRIES,
    TRANSIENT_RETRIES,
    TRUNCATED_TOOL_ARGS_PROMPT,
    _blank_stream_without_reasoning,
    _budget_exhausted_error,
    _continuation_wanted,
    _fallback_budget,
    _fallback_can_help,
    _join_continuation,
    _output_budget_exhausted,
    _rate_limit_delay,
    _rate_limit_may_retry,
    _thinking_nudge_wanted,
    _transient_delay,
    _transient_may_retry,
    _with_continuation,
    _with_thinking_nudge,
)
from blank_api.services.agent.notifications import (
    authored,
    render_hook_context,
    render_monitor_notifications,
    render_shell_notifications,
    render_subagent_notifications,
    render_workflow_notifications,
)
from blank_api.services.agent.progress import ProgressSentinel
from blank_api.services.agent.reminders import turn_reminders
from blank_api.services.agent.restart import (
    build_restart_messages,
    should_restart,
    summarize_changed,
)
from blank_api.services.agent.router import TIER_LABELS
from blank_api.services.agent.session_actions import drain_steer, guardian_reviews_for
from blank_api.services.agent.session_helpers import (
    filter_specs_by_turn_state,
    role_for_node,
    tool_profile,
)
from blank_api.services.agent.speculation import _clear_speculation, _start_speculation
from blank_api.services.agent.stall import StallBreaker
from blank_api.services.agent.usage import account_call, accumulate_usage, merge_usage
from blank_api.services.agent.verify_hook import check_command, failure_note, should_check
from blank_api.services.effort import (
    EffortPolicy,
    ThinkingConfig,
    resolve_turn_effort,
    thinking_budget_ceiling,
    tighten_for_step,
)
from blank_api.services.features import is_enabled as feature_enabled
from blank_api.services.guardian import Guardian
from blank_api.services.hooks import HookRunner
from blank_api.services.models.base import ChatMessage, ModelError, Usage
from blank_api.services.models.budget import grown_max_tokens, output_ceiling
from blank_api.services.permissions import MODE_DEFAULT, PermissionPolicy
from blank_api.services.tools.skills import (
    activate_from_tool_results,
    render_skill_activation,
)

EMPTY_RESPONSE_NUDGE = (
    "你上一条回复是空的（既没有正文，也没有工具调用）。请直接给出下一步："
    "要么调用工具继续完成任务，要么输出中文结论；不要再次返回空内容。"
)


async def _never_cancelled() -> bool:
    return False


@dataclass
class AgentSession:
    adapter: ModelAdapter
    gateway: ToolGateway
    context: ToolContext
    recorder: EventRecorder
    session_factory: async_sessionmaker[AsyncSession]
    provider_id: str
    provider_name: str
    goal: str
    # 本轮思考强度（effort）的裁决结果：关键词升档、模型封顶、thinking 关断回落
    # 在这里一次算清并缓存，call_model 每步复用，不每步重算、也不每步重发提醒。
    turn_effort: str = ""
    # 这一轮模型能不能看图（供应商声明 or 模型名像视觉模型）。
    # read_file 读到图片时按它决定是附图还是只回一句"看不到"，见 _append_tool_response。
    supports_vision: bool = False
    # 看不了图时请别的模型代看的次数。上限在 vision_proxy.MAX_PROXY_CALLS：
    # 模型会反复截图，没有上限就是给它一个无限花钱的按钮。
    vision_proxy_calls: int = 0
    # 这一档是"有人明确要的"（用户说了 ultrathink/ultracode，或供应商配置里手填了
    # reasoning_effort），不是"没人指定于是兜底出来的"。
    # 分阶段收紧只处理兜底档：用户明确要深想的时候，不该被我们的效率优化说服。
    effort_pinned: bool = False
    effort_reminder: str = ""
    effort_warning: str = ""
    # 计划模式已经提醒了几轮（1 起数）。完整版在第 1/6/11… 轮给，其余给精简版：
    # 逐字重复完整版会白烧上下文，完全不提又会让模型几轮之后忘掉只读约束。
    plan_reminder_turns: int = 0
    # 上一次催待办时，"距上次 update_plan 已经过了几轮"。用它做间隔判定，
    # 比另设一个倒计时计数器可靠：中间真的更新过待办，这个数会自己回到 0。
    todo_nagged_at: int = 0
    trace_id: str = ""
    # 回合归属（对标 Codex 的 turn_attribution：root_turn_id / parent_turn_id）。
    # 主代理这两项为空是**有意的**：根线程按"没有父的就是自己"在 root_thread_id() 里现算，
    # 父线程为空就是事实（没有被谁派下来），不是漏记。子代理复用同一个会话形状时显式赋值。
    root_trace_id: str = ""
    parent_trace_id: str = ""
    # 旧形状：启用 Skill 的正文直接进系统提示。新的主路径是 skill_catalog——
    # 清单（名字 + 一句话说明）进提示，正文由 skill 工具按需加载。
    skill_instructions: list[str] = field(default_factory=list)
    skill_catalog: list[dict] = field(default_factory=list)
    # 文件型子代理类型清单（名字 + 一句话说明）。只有自定义类型时才会渲染进提示：
    # 只列一个内置 general-purpose 是噪音，spawn_agent 的说明已经写了默认值。
    agent_catalog: list[dict] = field(default_factory=list)
    # 群聊等场景的强约束（Bot 身份、发言协议、本轮记录）。与 Skill 的"偏好"不同，
    # 这一段是任务规则，但仍不得覆盖安全规则、审批规则与沙箱边界。
    system_instructions: list[str] = field(default_factory=list)
    role_adapters: dict[str, ModelAdapter] = field(default_factory=dict)
    role_provider_ids: dict[str, str] = field(default_factory=dict)
    # 按需选模型（特性开关 model_routing）。router 为 None 时 call_model 完全走老路径；
    # routing_adapters 是「本次任务已选定的供应商」的适配器，路由只在这个集合里挑，
    # 绝不会把任务发给用户没为这个任务选过的供应商。
    router: Router | None = None
    routing_adapters: dict[str, ModelAdapter] = field(default_factory=dict)
    # 流式输出（特性开关 stream_output）。关着时 call_model 直接 bind_tools，
    # 与引入流式之前逐字节一致；开着时文字边到边推给实时通道。
    stream_output: bool = False
    # 推测性只读执行（特性开关 speculative_tools）：模型还在流式生成参数时，
    # 先把参数已完整落定的 read_file / glob / search_code 跑掉。只缓存 handler
    # 的结果——不落库、不发事件；真到执行点仍由网关走同一套权限与记账，
    # 参数对不上或没走到执行就丢弃。键是 工具名 + 参数指纹。
    speculative: dict[str, asyncio.Task] = field(default_factory=dict)
    # 工具表按档位裁剪（特性开关 tiered_tools）。默认 False —— 关着时 registry
    # 恒为 full 档，与裁剪功能上线前逐字节一致。
    tiered_tools: bool = False
    acceptance_criteria: list[str] = field(default_factory=list)
    # 上一个节点为什么把控制权交给了下一个节点（形状见 services/agent/transition.py）。
    # 边算出目标时写在这里，目标节点在入口把它落成 ``agent.transition`` 事件。
    # 刻意不放进 state：这是一次性的握手，写进 state 会跟着检查点留下一条"上一轮的
    # 理由"，恢复后可能被当成这一轮的解释。
    pending_transition: dict = field(default_factory=dict)
    # 任务创建时的结构化目标。constraints / out_of_scope 进首轮提示；不进就等于没约束。
    goal_spec: dict = field(default_factory=dict)
    # 每条验收条件对应的计划步骤 [{id, criterion, milestone_id, step_ids}]，与上一行同序。
    # 收尾判定时把步骤进度一并发给模型：它才知道"这条验收依赖的第 3 步根本没做"，
    # 而不是照着交付文本自己猜。
    acceptance_links: list[dict] = field(default_factory=list)
    max_steps: int = DEFAULT_MAX_STEPS
    # 用户这一轮贴的图片，形如 [{"name", "media_type", "data"(base64)}]。
    # 刻意不放进 state 的 messages：state 会被写进检查点，一张 8MB 的图 base64 之后
    # 11MB，每条消息存一遍，一次带图的任务就能把检查点表撑大十几兆。出站前才挂上去。
    vision_images: list[dict] = field(default_factory=list)
    # 单任务 token 预算。步数管不住成本：每步都重发一遍上下文，50 步可能花掉 4M。
    token_budget: int = DEFAULT_TOKEN_BUDGET
    # 只读调研模式：由意图判定打开，整个执行回合只放行只读工具。
    readonly: bool = False
    # 纯聊天：没有工作目录，也没有工具。create_plan 直接作答，不拆计划、不拍快照。
    chat_only: bool = False
    # 用户明确要求本轮不要调用工具：可能有工作目录，但同样直接作答。
    no_tools: bool = False
    # 用户只要文件/目录清单：工具表已在装配层收窄到 list_files/glob。
    list_only: bool = False
    permissions: PermissionPolicy = field(default_factory=PermissionPolicy)
    # 本任务的沙箱档位（off / workspace / workspace-net）。审批模式与它正交：
    # 这里回答"跑在哪"，permissions.mode 回答"问不问"。两者都进 turn.context。
    sandbox_tier: str = "workspace"
    # 场景 key（dev / docs / daily / brainstorm / reverse）。
    #
    # 执行期需要它做两件事：只读场景收到"动手"的请求时要给出明确回答（而不是让模型
    # 拿着空工具表自由发挥、把上一轮的结果再讲一遍），逆向场景要把写入重定向到分析区。
    # 工具可见性那层已经由注册表与网关管住，这里是语义层。
    scenario: str = "dev"
    is_cancelled: Callable[[], Awaitable[bool]] = _never_cancelled
    # 当前任务状态（cancelled / paused / running …）。取消与暂停是两种语义：
    # 前者是终态，后者只是"停下等人"，恢复后还要接着跑。只有 is_cancelled 一个
    # 布尔时，暂停只能被冒充成取消——用户会以为活儿作废了。
    current_status: Callable[[], Awaitable[str]] | None = None
    compactor: ContextCompactor = field(default_factory=ContextCompactor)
    hooks: HookRunner = field(default_factory=HookRunner)
    # 最近一次组装的上下文 token 估算，前端"上下文 8.2k"那一行读它。
    context_tokens: int = 0
    # 本回合（这一个 AgentSession）的用量累计。Codex 的 token_usage_record 同时写
    # 单次/回合/线程三个口径，为的是"这一轮花了多少"和"这个任务累计花了多少"
    # 都是查出来的事实，而不是读出时求和推出来的。
    turn_usage: dict = field(default_factory=dict)
    # 空转断路器：这一回合已经试过哪些调用、失败成什么样。判的是"重复"，不是"能力"，
    # 所以只活在内存里，不跨进程也不跨轮（见 agent/stall.py 的口径说明）。
    stall: StallBreaker = field(default_factory=StallBreaker)
    # 进展哨兵：判「这一步有没有带来新信息」。空转断路器只认「同签名失败两次」，
    # 而真机里更贵的是「每次参数都不同、目标没变」——同一文件重写 6 次。见 agent/progress.py。
    progress: ProgressSentinel = field(default_factory=ProgressSentinel)
    # 空闲压缩的两个输入：距上次压缩跑了多少步、距上次模型调用过了多久。
    # 不看这两个，1M 窗口上的百分比水位等于没有水位（永远到不了 820K）。
    # 最近一次工具失败的原文：重置后交接单要把「卡在哪」带过去。
    last_error_text: str = ""
    # 改完自动校验的节流：改了几次、隔了几步。没配命令时这两格不参与任何判断。
    edits_since_check: int = 0
    steps_since_check: int = 0
    # 校验命令的超时：默认 60 秒。它跑在每一步之前，跑太久等于卡住主循环。
    post_edit_check_timeout: float = 60.0
    steps_since_compact: int = 0
    last_activity_at: float = 0.0
    # 已经被记录过的问题调用：节点会因中断被重放，不记账就会重复写 question.* 事件。
    recorded_questions: set[str] = field(default_factory=set)
    # 「替你定的」账本：用户没答、按推荐默认值走下去的偏好题。交付正文要据此说明，
    # 否则用户会把服务器替他做的选择当成自己的选择。同一道题只留最后一次结论。
    assumptions: list[dict] = field(default_factory=list)
    # 本次回答里被代答的问题 id 与值，供 _dispatch 标出「用户没答」。
    question_defaults: list[dict] = field(default_factory=list)
    # 用户在答题卡上写的一句话补充与逐题备注（对齐 Claude AskUserQuestion 的
    # response / annotations）。preview 不进模型上下文，只把 notes 渲染进去。
    question_response: str = ""
    question_annotations: dict[str, dict] = field(default_factory=dict)
    # 会话归属与本次运行开始时读到的会话目标（ProposeGoal）。thread_ref 是写目标
    # 的落点；session_goal 是初始快照，具体注入由 runtime 在首轮提示里完成。
    thread_ref: str = ""
    session_goal: str = ""
    # 目标提案合成的问题卡：call_key → {qid, condition}。propose_goal 不在
    # request_user_input 里，恢复后要靠这张表把答案对回具体那条提案。
    goal_questions: dict[str, dict] = field(default_factory=dict)
    goal_answers: dict[str, str] = field(default_factory=dict)
    # 「写之前先确认」的三本账（见 agent/unknowns.py）：
    #   asked_facts   —— 已经就哪些值问过用户，同一处不反复问（问了没用也得记住）；
    #   allowed_facts —— 用户确认过"这个值就是真的"，之后不再拦；
    #   confirmed_text—— 用户给的具体值，进"已知事实"语料，免得刚给的号码下一步又被当成编的。
    asked_facts: set[str] = field(default_factory=set)
    allowed_facts: set[str] = field(default_factory=set)
    confirmed_text: list[str] = field(default_factory=list)
    # 中途插话（steer）的度量：次数与生效步，用来说明人机接力是否真的省事。
    steer_metrics: dict = field(default_factory=lambda: {"count": 0, "steps": []})
    # 已经消费到的 steer 事件 seq，防止同一条插话被反复注入
    steer_cursor: int = 0
    # 独立审查员：默认关闭（无适配器），由 runtime 按 BLANK_GUARDIAN 装配。
    guardian: Guardian = field(default_factory=Guardian)
    # 跨窗口交接：notes 在压缩后与换窗口后的第一次模型调用时注入
    notes: Any = None
    memory: Any = None
    shell: Any = None
    # 钩子给的 additionalContext：只注入下一模型调用一次，不写回检查点。
    # 它可能包含外部系统的实时信息，不该像历史消息那样被压缩器反复折叠。
    hook_context: list[dict] = field(default_factory=list)
    # pre_compact 钩子给的压缩指令：只活到下一次摘要调用为止（用完即清）。
    # 它作用于"这一次压缩"，不是会话级偏好，留下来只会让下一轮摘要照着上一次的
    # 特殊要求写。
    compact_instructions: str = ""
    # 分层指令的来源（只用于审计，不重复进 prompt）
    instruction_layers: list = field(default_factory=list)
    notes_injected: bool = False
    # 工作区快照只拍一次，时机是「意图判定为动作类、第一个动作之前」。
    # 纯问答任务不写工作区，也就不拍——大仓库里那一下就是几十秒白等。
    snapshot_id: str = ""
    snapshot_ready: bool = False
    # 代理树位置：子代理事件靠这两个字段还原"谁在哪个分支上干活"。
    depth: int = 0
    agent_path: str = "root"
    # 父会话到当前这一步为止的完整对话（含系统提示），供 fork 子代理继承。
    # 每次执行工具前由 execute_action_node 刷新，只活在进程内存里：恢复时那一趟
    # 会按同一条路径重新算出来，不需要跟着检查点存一份可能过期的副本。
    conversation_snapshot: list[dict] = field(default_factory=list, repr=False)
    # 工具输出瘦身的账：指纹 → 第几步出现过（相同输出只发一次），
    # 以及累计省下的字符数。省了多少必须能回答，否则"减 token"只是口号。
    output_seen: dict[str, int] = field(default_factory=dict)
    trimmed_chars: int = 0
    trim_events: list[dict] = field(default_factory=list)
    # 上一条 turn.context 快照的指纹：策略没变就不重复发（见 emit_governance）。
    governance_digest: str = ""
    # 上一条快照里的 sandbox 事实块：降级判定只读这几项，不存整份快照。
    governance_sandbox: dict = field(default_factory=dict)
    # 上一条 world.state 快照的指纹：环境没变就不重复发（见 emit_world_state）。
    world_digest: str = ""
    # 做这次压缩的那一笔供应商调用的 id（对标 Codex `compaction_response_id`）。
    # 每次 summarize_history 先清空再写，所以压缩记录里那个 id 一定是"这一窗"的那笔，不是上一窗的。
    compaction_response_id: str = ""
    # 真的执行过的工具次数（拦截/驳回/重放都不算）。给"能不能重试模型调用"当判据，见 tool_effects。
    effects: int = 0

    @property
    def tool_effects(self) -> int:
        """本会话里已经**真的执行过**的工具次数（不含拦截、驳回、重放）。

        存在的唯一目的：给"要不要重试一次模型调用"提供一条客观判据。模型调用本身
        没有副作用，但这条计数让"重试期间发生过工具执行"这件事可判定——一旦成立，
        重试就从"再问一遍"变成"可能把写操作再跑一遍"，必须立刻放弃。
        """
        return self.effects

    @property
    def permission_mode(self) -> str:
        return self.permissions.mode or MODE_DEFAULT

    def drain_hook_context(self) -> list[dict]:
        """取走待注入的 additionalContext；宁可少注入一次，也不重复占上下文。"""
        items = list(self.hook_context)
        self.hook_context.clear()
        return items

    @property
    def root_thread_id(self) -> str:
        """引起这一整棵线程树的那条线程。

        顶层会话没有父，它的根就是自己——这不是兜底，是定义。真取不到 trace_id 时返回空串，
        空串在账本里读作"当时没记"，不许读成"根是一条空线程"。
        """
        return self.root_trace_id or self.trace_id

    @property
    def run_id(self) -> str:
        """这一轮（run）的 id 只有一个真源：事件记录器。

        事件行本来就带 `run_id` 列，账本行要按轮筛就必须用同一个值。在这里再拿
        会话字段"传一次"等于多造一个可能与其不符的副本，所以直接从 recorder 读。
        """
        return str(getattr(self.recorder, "run_id", "") or "")

    @property
    def origin_run_id(self) -> str:
        """引起这一整棵树的发起轮。真源同样只有事件记录器一个。

        它和 `run_id` 的差别只在团队链上：一轮里每个发言成员各有自己的 run，
        而发起轮整轮只有一个——放行续跑（`…-resume`）也算同一轮。
        """
        return str(getattr(self.recorder, "origin_run_id", "") or "")

    async def emit_governance(self, node: str, step: int, adapter: ModelAdapter, tier: str) -> dict:
        """把「这一步被什么策略管着」写进事件流；策略没变就不重复发。

        去重是为了让人读得下去：50 步的重型任务如果每步都贴一遍相同的 300 字节快照，
        时间线就成了噪声板，而真正要看的信号是「中途变了」。第一条必发，之后只在指纹
        变化时发。返回的快照本身不受是否发送影响，调用方拿到的总是当前值。
        """
        payload = governance.turn_context(
            node=node,
            step=step,
            role=role_for_node(node),
            model=adapter.config.model,
            provider=self.provider_name,
            reasoning_effort=getattr(adapter.config, "reasoning_effort", "") or "",
            verbosity=getattr(adapter.config, "verbosity", "") or "",
            tier=tier,
            permission_mode=self.permission_mode,
            permissions=self.permissions.snapshot(),
            guardian_mode=getattr(self.guardian, "mode", "") or "",
            readonly=self.readonly,
            workspace_root=str(self.context.root),
            sandbox_tier=self.sandbox_tier,
            max_steps=self.max_steps,
            token_budget=self.token_budget,
            depth=self.depth,
            agent_path=self.agent_path,
            instruction_layers=self.instruction_layers,
            # 路径授权要按工具层真正用的那份 SafetyPolicy 报，不能在这里再 load 一次：
            # 两份策略各自读设置，出问题时快照与执行就会各说各话。
            safety=getattr(self.context, "safety", None),
        )
        digest = governance.digest(payload)
        if digest != self.governance_digest:
            self.governance_digest = digest
            await self.recorder.add("turn.context", node, payload)
        # 「原来拦得住、现在拦不住」必须是一眼可见的事实，而不是两条快照的差集。
        # 放在新快照之后：先记下现在的样子，再告警它比刚才弱在哪里；升级不告警。
        sandbox = payload.get("sandbox")
        downgrade = governance.boundary_downgrade(self.governance_sandbox, sandbox)
        self.governance_sandbox = dict(sandbox) if isinstance(sandbox, dict) else {}
        if downgrade:
            await self.recorder.add(
                "boundary.downgraded", node, {"step": step, "tier": tier or "", **downgrade}
            )
        return payload

    async def emit_world_state(self, node: str) -> dict:
        """把「这一步处在什么世界」写进事件流；世界没变就不重复发。

        对标 Codex 的 `world_state`（全量快照 + 内容哈希）。和 emit_governance 是两条记录、
        两个问题：策略变没变 vs 环境变没变。中途有人（常常是 Agent 自己）改了 AGENTS.md、
        换了虚拟环境、或者任务跑过午夜，这里就会出现第二条——那正是事后要指认的时刻。

        与 Codex 有一处刻意的偏离：`operating_mode.model` 记的是本会话主模型，不是这一步
        被路由到的那个。按档位路由的模型每一步都可能不同，把它算进指纹等于每步都宣称
        「世界变了」，去重直接失效；那一路由事实本来就写在 turn.context 里，各归各位。
        """
        payload = governance.world_state(
            permission_mode=self.permission_mode,
            model=self.adapter.config.model,
            provider=self.provider_name,
            readonly=self.readonly,
            guardian_mode=getattr(self.guardian, "mode", "") or "",
            workspace_root=str(self.context.root),
            instruction_layers=self.instruction_layers,
            shell=self.shell,
            context_window=self.compactor.context_window,
            trigger_ratio=self.compactor.trigger_ratio,
            reserve_tokens=self.compactor.reserve_tokens,
            trigger_at=self.compactor.trigger_tokens(),
        )
        digest = governance.world_state_digest(payload)
        if digest != self.world_digest:
            self.world_digest = digest
            await self.recorder.add("world.state", node, payload)
        return payload

    async def ask(self, state: AgentState, prompt: str, node: str, *, messages: list[dict] | None = None) -> dict:
        messages = list(messages) if messages is not None else list(state.get("messages") or [])
        # 空 prompt 表示"不需要再补一句人话"：工具回执本身就是下一步的输入。
        # 对齐 Claude Code：工具结果返回后直接继续推理，而不是每步塞一条合成的用户消息。
        if str(prompt or "").strip():
            messages = messages + [authored({"role": "user", "content": prompt}, self.run_id)]
        # 中途插话：在每次模型调用前取一次，插话在"下一步"生效，撤回不了已经跑完的动作
        messages = messages + await drain_steer(self, node, int(state.get("steps") or 0))
        # 条件 Skill（frontmatter 里的 paths）：文件工具碰到匹配路径后，下一次调用前
        # 才把'现在可以用了'告诉模型。触发取自工具台账而不是内存标记——审批恢复会
        # 重建会话目录，重放检查点里的结果就能把已激活的集合原样找回来。
        activated = activate_from_tool_results(
            getattr(self.context, "skills", None), state.get("tool_results") or ()
        )
        if activated:
            messages = messages + [
                authored(
                    {"role": "system", "content": render_skill_activation(activated)},
                    self.run_id,
                )
            ]
            await self.recorder.add(
                "skills.activated",
                node,
                {
                    "step": int(state.get("steps") or 0),
                    "skills": [
                        {"skill": item["name"], "path": item["path"]} for item in activated
                    ],
                },
            )
        response, usage = await self.call_model(messages, node, step=int(state.get("steps") or 0))
        if not str(response.text or "").strip() and not response.tool_calls:
            # 推理型模型可能把输出预算全烧在 reasoning 上，正文与工具调用一起空。
            # 这种「什么都没说」不是答复：放过去会让零交付一路走到收尾并被判成功
            # （真机 9eac5bed）。先留一条可读事实，再明确要求一次输出；仍空就失败。
            await self.recorder.add(
                "model.empty_response",
                node,
                {
                    "attempt": 1,
                    "model": response.model,
                    "finish_reason": response.finish_reason,
                    "role": role_for_node(node),
                    "usage": dict(usage or {}),
                },
            )
            await self.recorder.add(
                "model.empty_response.retry",
                node,
                {"attempt": 2, "model": response.model, "role": role_for_node(node)},
            )
            retry_messages = [
                *messages,
                authored({"role": "system", "content": EMPTY_RESPONSE_NUDGE}, self.run_id),
            ]
            retry, retry_usage = await self.call_model(
                retry_messages, node, step=int(state.get("steps") or 0)
            )
            usage = merge_usage(usage, retry_usage)
            if not str(retry.text or "").strip() and not retry.tool_calls:
                await self.recorder.add(
                    "model.empty_response",
                    node,
                    {
                        "attempt": 2,
                        "model": retry.model,
                        "finish_reason": retry.finish_reason,
                        "role": role_for_node(node),
                        "usage": dict(retry_usage or {}),
                    },
                )
                raise ModelError(
                    "model_empty_response",
                    f"模型 {retry.model or self.adapter.config.model} 连续两次返回空响应"
                    "（既没有正文也没有工具调用），已停止本轮",
                )
            response = retry
        assistant: dict[str, Any] = authored({"role": "assistant", "content": response.text}, self.run_id)
        if response.tool_calls:
            assistant["tool_calls"] = response.tool_calls
        return {
            "text": response.text,
            "tool_calls": response.tool_calls,
            "usage": usage,
            "messages": [*messages, assistant],
        }

    async def ensure_snapshot(self, node: str = "create_plan") -> str:
        """动手之前留一份原样。已经拍过就什么都不做。

        快照是安全网，不是前置条件：拍不了也要继续跑（单文件回滚另有写入前备份兜底），
        但必须在事件里说清楚为什么没拍——静默跳过会让人以为还有一份可以回滚的副本。

        审批恢复会重建 AgentSession，内存标记随之丢失，所以还要回查磁盘上已有的快照，
        否则每次批准都会再复制一遍整个工作区。
        """
        if self.snapshot_ready or self.snapshot_id:
            return self.snapshot_id
        from blank_api.services.sandbox import SnapshotStore

        store = SnapshotStore()
        try:
            existing = await asyncio.to_thread(store.list, self.context.task_id)
        except Exception:  # noqa: BLE001 - 查不到就当作没有，重新拍一份更安全
            existing = []
        if existing:
            self.snapshot_id = str((existing[-1] or {}).get("id") or "")
            self.snapshot_ready = True
            await self.recorder.add("snapshot.reused", node, {"snapshot_id": self.snapshot_id})
            return self.snapshot_id
        try:
            # capture() 是同步的文件遍历，必须放进线程：工作区指到大仓库时会把事件循环
            # 占住几十秒——表现就是任务启动之后后端连 /health 都不回，界面上像彻底卡死。
            snapshot = await asyncio.to_thread(
                store.capture,
                str(self.context.root),
                reason="任务执行前快照",
                task_id=self.context.task_id,
            )
        except Exception as error:  # noqa: BLE001 - 任何快照问题都不该中断任务
            self.snapshot_ready = True
            await self.recorder.add("snapshot.failed", node, {"reason": str(error)})
            return ""
        self.snapshot_id = str(snapshot.get("id") or "")
        self.snapshot_ready = True
        await self.recorder.add(
            "snapshot.created",
            node,
            {
                "snapshot_id": self.snapshot_id,
                # 大仓库有上万条，事件里只放个摘要，完整清单在 meta.json
                "files": snapshot["files"][:200],
                "file_count": len(snapshot["files"]),
                "copied": snapshot.get("copied", True),
                "skipped_reason": snapshot.get("skipped_reason", ""),
            },
        )
        return self.snapshot_id

    def notes_handoff(self) -> str:
        """压缩或换窗口时要带回来的交接笔记；没有笔记时返回空串。"""
        store = self.notes
        if store is None:
            return ""
        try:
            return store.read(self.context.task_id).handoff()
        except Exception:  # 笔记是可选的，读写失败绝不能中断任务
            return ""

    async def _precompact_gate(self, node: str) -> None:
        """压缩前的钩子：把它们的输出带进这一次摘要提示词（上游 PreCompact 语义）。

        刻意不阻断：压缩是"必须发生"的，钩子说"别压"没有可执行的含义——
        不许它压只会让下一次调用超窗失败。它能做的是补充"哪段必须保住"。
        """
        results = await self.hooks.run(
            "pre_compact", "auto", {"trigger": "auto", "custom_instructions": ""}
        )
        if not results:
            return
        await self.recorder.add(
            "hook.completed",
            node,
            {"event": "pre_compact", "results": [item.as_dict() for item in results]},
        )
        text = "\n".join(
            (item.additional_context or item.output or "").strip() for item in results
        ).strip()
        if text:
            self.compact_instructions = text[:4000]
            await self.recorder.add(
                "hook.compact_instructions",
                node,
                {"chars": len(self.compact_instructions)},
            )

    async def summarize_history(self, folded: list[dict], previous: str) -> str:
        """把滑出上下文窗口的历史折叠进五要素摘要。

        这里直接调用 adapter.invoke，不经过 call_model —— 否则压缩会递归触发压缩。
        429 仍走与正文同一套退避：压缩失败同样会把整轮判死，不能因为它是"幕后那一笔"
        就少给两次机会。
        """
        prompt = build_summary_prompt(
            folded, previous, instructions=self.compact_instructions
        )
        # 指令只属于这一次压缩：摘要器回话后立刻清掉，下一轮换文不让上一轮的
        # 特殊要求继续生效。
        self.compact_instructions = ""
        chat = [ChatMessage(role=item["role"], content=item["content"]) for item in prompt]
        started = time.perf_counter()
        # 先清空再调：这一笔失败或没返回 id 时，绝不能把上一次压缩的 id 当成这次的。
        self.compaction_response_id = ""
        try:
            response = await self._invoke_with_retry(chat, node="context_compact", role="summarizer")
        except ModelError:
            await self._record_usage("context_compact", "", Usage(), 0, "error", role="summarizer")
            raise
        await self._record_usage(
            "context_compact",
            response.model,
            response.usage,
            int((time.perf_counter() - started) * 1000),
            "ok",
            role="summarizer",
            response_id=response.response_id,
        )
        # 压缩自己也是花真钱的一笔调用，它的供应商 id 要能被压缩记录指认（对标 Codex 的
        # `compaction_response_id`）。只记指针，不复制用量：那笔的 token 明细已经在
        # `model.usage`（node=context_compact）里，抄一份进压缩事件就会有两处会写歪的账。
        self.compaction_response_id = response.response_id or ""
        return render_summary(load_summary_json(response.text))

    async def _routed_adapter(
        self, node: str, step: int, default: ModelAdapter
    ) -> tuple[ModelAdapter, str]:
        """按需选模型：在本任务的候选里挑「够用且最便宜」的那个。

        返回 (适配器, 档位)。档位是第二步要用的信息——同一个决定既决定了"用哪个
        模型"，也决定了"给它看多少个工具"，两件事分开发两次判断就会分叉。

        三条边界：
        * 打分只看已有状态，不额外调模型——路由自己花一次模型调用，省下的钱就没了。
        * 选中的供应商必须在 routing_adapters 里。不在就退回默认：宁可放弃省钱，
          也不能把任务发给用户没为这个任务选过的供应商。
        * needs_tools 一律按 True 算。这几个节点都可能返回工具调用，把一个不支持
          工具的模型选进来，只会在下一轮变成一次没人注意的静默降级。
        """
        decision = self.router.choose(
            node=node,
            context_tokens=self.context_tokens,
            step=step,
            needs_tools=True,
            has_criteria=bool(self.acceptance_criteria),
        )
        picked = self.routing_adapters.get(decision.provider_id)
        if picked is None:
            # 退回默认供应商时也退回全量工具表：这一步没有"按需"可言，
            # 用一个没被选中的档位去裁默认模型的工具，纯属无据可依。
            return default, ""
        switched = picked.config.name != default.config.name
        # 记账在返回之前做：这条事件发出去之后，用户就能在收尾里看到省了多少，
        # 而那个比值是这个 beta 特性该不该转正的唯一依据。
        self.router.note_decision(decision, switched=switched)
        # 事件里同时给「为什么选它」和「为什么没选别人」，否则路由就是个黑盒：
        # 出了问题只能猜，而猜错的代价是换个模型再跑一次。
        await self.recorder.add(
            "model.routed",
            node,
            {
                **decision.as_dict(),
                "default": default.config.name,
                "switched": switched,
                "tier_label": TIER_LABELS.get(decision.tier, decision.tier),
            },
        )
        return picked, decision.tier

    async def _scope_tools(self, node: str, tier: str) -> None:
        """按档位收窄这一轮下发的工具表。

        只在可见集合真的变了时记一条事件：每步都记会把活动流刷成噪音，而人想知道
        的只有"什么时候菜单变了、变成什么样"。被藏起来的名字也一并放进事件里，
        否则"工具没了"在界面上永远是个无法解释的现象。
        """
        daily = str(getattr(self.gateway.scenario, "key", "") or "") == "daily"
        if not self.tiered_tools and not daily:
            # 开关关着时连 set_profile 都不调：它虽然只会把 full 写回 full，
            # 但"绝对不动"比"动了但结果一样"更容易证明。
            # 日常场景是唯一例外：2026-11-28 星火 daily 三题实测，lean 视图
            # 3/3 解出、测试全绿，token 从 686,764 降到 307,065（-55%），
            # 因此不再等 beta 开关，日常默认走 lean。
            return
        profile = tool_profile(tier, daily=daily)
        if not self.gateway.registry.set_profile(profile):
            return
        await self.recorder.add(
            "tools.scoped",
            node,
            {
                "profile": profile,
                "tier": tier or "unrouted",
                "tier_label": TIER_LABELS.get(tier, "") if tier else "",
                "visible": self.gateway.registry.visible_names(),
                "hidden": self.gateway.registry.deferred_names(),
            },
        )

    def _resolve_turn_effort(self, messages: list[dict]) -> bool:
        """一轮一次：算清本轮 effort 并缓存，call_model 每步复用。

        关键词（ultrathink / ultracode）从本轮用户输入里找；请求档位取供应商
        配置的 ``reasoning_effort``；封顶与 thinking 关断回落由 effort 模块裁决。
        返回是否本次刚算的（首次调用），调用方据此决定要不要记告警事件。
        """
        if self.turn_effort:
            return False
        model = str(getattr(self.adapter.config, "model", "") or "")
        requested = str(getattr(self.adapter.config, "reasoning_effort", "") or "")
        result = resolve_turn_effort(
            requested,
            model=model,
            policy=EffortPolicy(),
            thinking=ThinkingConfig(),
            keyword_text=_effort_keyword_text(messages),
        )
        self.turn_effort = result.level
        # 关键词升档，或供应商配置里手填了 reasoning_effort——两种都是"有人明确要的"。
        # 只有"没人指定、兜底出来的"那一档才允许按阶段往下收。
        self.effort_pinned = bool(result.from_keyword) or bool(requested.strip())
        # 工具层展开 Skill/命令正文里的 ${CLAUDE_EFFORT} 时读的是上下文上这份：
        # 占位符要的是本轮**实际生效**的档位，不是展开方手头能凑出来的默认档。
        self.context.turn_state["effort"] = self.turn_effort
        self.effort_reminder = result.reminder or ""
        self.effort_warning = result.warning or ""
        return True

    def _step_effort(self, node: str) -> str:
        """这一步实际发出去的档位。

        轮次裁决给出的是**上限**（用户设的、或兜底出来的），这里按阶段往下收：
        规划要想清楚、执行要动手、收尾只是把做完的事说一遍。实测同一轮里
        收尾与规划加起来不到 1k 推理 token，而执行里一次整文件重写就能吃掉 8k——
        按阶段收紧省的正是"每一小步都按最重的那步在思考"。

        用户显式要的档位（ultrathink / ultracode / 供应商配置里的 reasoning_effort）
        时整轮不降：他要的是深想，不是被我们的效率优化说服。
        关掉 adaptive_effort 就完全回到轮次档位。
        """
        if self.effort_pinned:
            return self.turn_effort
        if not feature_enabled("adaptive_effort"):
            return self.turn_effort
        return tighten_for_step(self.turn_effort, node)

    def _thinking_payload(self, adapter: ModelAdapter) -> dict | None:
        """把 ThinkingConfig 转成 Anthropic 的 ``thinking`` 参数。

        ``auto`` 不发（让模型自己决定），``off`` 发 disabled，``extended`` 发
        enabled + 预算。预算上限是模型输出上限减一（对标上游 lxr）。
        当前没有配置源，默认 auto，因此通常返回 None。
        """
        thinking = ThinkingConfig()
        if thinking.mode == "off":
            return {"type": "disabled"}
        if thinking.mode == "extended":
            # 用「这次真的会下发」的输出预算，而不是配置值：预算放大之后
            # 思考上限必须跟着重算，否则 budget 会顶到 max_tokens 之上被供应商 400。
            max_tokens = adapter.payload_max_tokens()
            budget = thinking.budget_tokens or thinking_budget_ceiling(max_tokens)
            return {"type": "enabled", "budget_tokens": budget}
        return None

    async def _grow_budget(
        self, adapter: ModelAdapter, error: ModelError, node: str, role: str, attempt: int
    ) -> bool:
        """把这次请求的输出预算放大一档。返回"真的放大了"。

        顶到模型上限就返回 False——调用方据此直接失败，而不是重发一次注定一样的
        请求。这也是 Claude Code 那边的口径：放大要有个头，头就是模型自己给的上限。
        """
        current = adapter.payload_max_tokens()
        grown = grown_max_tokens(current, adapter.config.model, steps=attempt)
        if grown <= current:
            return False
        adapter.max_tokens_override = grown
        await self.recorder.add(
            "model.budget_raised",
            node,
            {
                "attempt": attempt,
                "from": current,
                "to": grown,
                "ceiling": output_ceiling(adapter.config.model),
                "reasoning_events": error.reasoning_events,
                "reasoning_chars": error.reasoning_chars,
                "finish_reason": error.finish_reason,
                "role": role,
            },
        )
        return True

    async def _maybe_post_edit_check(self, node: str, step: int, changed_this_step: bool) -> None:
        """改完自动校验：成功沉默，失败把原文塞进这一次调用。

        节流在 `verify_hook.should_check` 里：改够次数、隔够步数才跑，
        否则一次重构会把测试跑成刷屏。没有配置命令时整段是空转（零成本）。
        """
        command = check_command()
        if not should_check(
            command=command,
            edits_since_check=self.edits_since_check,
            steps_since_check=self.steps_since_check,
            changed_in_this_step=changed_this_step,
        ):
            self.steps_since_check += 1
            return
        self.edits_since_check = 0
        self.steps_since_check = 0
        from blank_api.services.tools.shell import execute_command

        try:
            result = await execute_command(
                command,
                self.context.root,
                float(self.post_edit_check_timeout),
                shell=True,
                safety=getattr(self.context, "safety", None),
                tier=str(getattr(self.context, "sandbox_tier", "") or ""),
            )
        except Exception as error:  # 校验本身起不来，不能反过来把任务打断
            await self.recorder.add(
                "verify.skipped", node, {"command": command, "reason": str(error)[:200]}
            )
            return
        exit_code = int(result.get("exit_code") or 0)
        if exit_code == 0:
            # 成功什么都不说：安静的那一半才是这机制能长期开着的原因。
            await self.recorder.add("verify.passed", node, {"command": command, "step": step})
            return
        output = str(result.get("stdout") or "") + str(result.get("stderr") or "")
        note = failure_note(command, exit_code, output)
        self.hook_context.append({"event": "verify.failed", "tool": "", "text": note})
        await self.recorder.add(
            "verify.failed",
            node,
            {"command": command, "exit_code": exit_code, "tail": output[-600:]},
        )

    async def call_model(self, messages: list[dict], node: str, *, step: int = 0) -> tuple[Any, dict]:
        role = role_for_node(node)
        adapter = self.role_adapters.get(role, self.adapter)
        tier = ""
        if self.router is not None and self.router.active:
            adapter, tier = await self._routed_adapter(node, step, adapter)
        if not adapter.config.supports_tools:
            # 选中的供应商其实不支持工具调用，退回默认模型。档位也要一起退：
            # 它是「给这个模型看多少工具」的依据，模型换了依据就失效了。
            adapter, tier = self.adapter, ""
        # 改完自动校验：跑完再说别的。失败原文会进这一次调用的 hook_context。
        await self._maybe_post_edit_check(node, step, changed_this_step=self.edits_since_check > 0)
        # 治理快照必须在真正调用之前落下：这一步可能失败、可能被中断，
        # 而「当时是哪个模型、哪套审批与沙箱策略在管」恰恰是失败之后最该能看到的东西。
        await self.emit_governance(node, step, adapter, tier)
        # 每个角色可能挂着不同的模型，窗口大小不同；水位必须按"这次要用的窗口"算。
        window = int(getattr(adapter.config, "context_window", 0) or 0)
        if window and window != self.compactor.context_window:
            self.compactor.context_window = window
        # 环境快照同样落在真正调用之前，但刻意放在「窗口对齐之后」：
        # 记在这条里的水位必须是这一步真正要用的那个。放在对齐之前，首条快照会说 0，
        # 而这个数会进证据包被人当成当时的实情。
        await self.emit_world_state(node)
        covered_before = self.compactor.covered
        # PreCompact 只在"这一次真的要压"时跑：压缩不可逆，钩子想保住哪段历史
        # 只有这一次机会。跑在 build 之前，指令由 summarize_history 带进摘要提示词。
        idle_seconds = (time.monotonic() - self.last_activity_at) if self.last_activity_at else None
        if self.compactor.over_trigger(
            messages, steps_since_compact=self.steps_since_compact, idle_seconds=idle_seconds
        ):
            await self._precompact_gate(node)
        file_state = getattr(self.context, "file_state", None)
        root = getattr(self.context, "root", None)
        # 快照只列仍在磁盘上的文件；被 shell 删掉的路径不能继续作为「当前状态」，
        # 它的旧读取结果也不该被折成指向快照的指针。
        snapshot_paths = {
            path
            for path in (file_state.export() if file_state is not None else {})
            if root is not None and (Path(root) / path).is_file()
        }
        compacted = await self.compactor.build(
            messages,
            self.summarize_history,
            author_run_id=self.run_id,
            steps_since_compact=self.steps_since_compact,
            idle_seconds=idle_seconds,
            snapshot_paths=snapshot_paths,
        )
        report = self.compactor.last_report
        # 压缩真的动过文件历史才补快照；否则模型手里的最新回执就是现状。
        if file_state is not None and (report.folded or report.micro.applied):
            snapshot = file_state.render_snapshot(root=root)
            if snapshot:
                compacted = _insert_handoff(compacted, snapshot, run_id=self.run_id)
        self.context_tokens = report.tokens_after
        self.last_activity_at = time.monotonic()
        if report.folded or report.covered > covered_before:
            self.steps_since_compact = 0
        else:
            self.steps_since_compact += 1
        # 上下文重置（BETA，默认关）：步数、上下文、无进展三条同时成立才拆会话。
        # 拆掉之后只留「system + 交接单」两条——任何"顺带保留"的历史都会把腐烂搬过去。
        if feature_enabled("context_restart"):
            idle_steps = max(0, step - max(self.progress.last_evidence, 1))
            reason = should_restart(
                steps=step,
                tokens=int(report.tokens_after or 0),
                idle_steps=idle_steps,
            )
            if reason:
                system_text = next(
                    (str(item.get("content") or "") for item in compacted if item.get("role") == "system"),
                    "",
                )
                compacted = build_restart_messages(
                    system=system_text,
                    goal=self.goal,
                    changed=summarize_changed(self.progress.writes),
                    unverified=self.progress.unverified,
                    last_error=self.last_error_text,
                    notes=self.notes_handoff(),
                )
                # 摘要与折叠游标属于旧历史，留着会让下一次压缩按错位的下标切。
                self.compactor.covered = 0
                self.compactor.summary = ""
                self.progress.last_evidence = step
                await self.recorder.add(
                    "context.restarted",
                    node,
                    {
                        "reason": reason,
                        "steps": step,
                        "tokens_before": report.tokens_after,
                        "changed": summarize_changed(self.progress.writes),
                    },
                )
        # 交接笔记：压缩后必带（摘要会丢操作细节），换窗口后的第一次调用也带一次。
        # 开关关掉就整块跳过：笔记本身要占上下文，长对话里有人宁可让摘要独扛；
        # 注意跳过时也不置 notes_injected，否则关掉再打开就再也注入不进去了。
        handoff_block = ""
        if feature_enabled("handoff_notes") and (
            report.folded or self.compactor.covered > covered_before or not self.notes_injected
        ):
            self.notes_injected = True
            block = self.notes_handoff()
            if block:
                handoff_block = block
                compacted = _insert_handoff(compacted, block, run_id=self.run_id)
        # 后台钩子（配置 async:true）跑完的结果：先记审计，再取走退出码 2 的唤醒。
        # 唤醒必须落在这一次模型调用之前——否则"后台跑完了"只是日志，
        # 模型永远不知道外部检查说了什么（#119）。
        for item in self.hooks.drain_completed():
            await self.recorder.add(
                "hook.completed",
                node,
                {"event": item.event, "async": True, "results": [item.as_dict()]},
            )
        wakeups = self.hooks.drain_wakeups()
        if wakeups:
            self.hook_context.extend(
                {
                    "event": str(item.get("event") or "hook"),
                    "tool": str(item.get("tool") or ""),
                    "text": f"后台钩子以退出码 2 结束：{str(item.get('text') or '').strip()}",
                    "wake": True,
                }
                for item in wakeups
            )
            await self.recorder.add(
                "hook.wakeup_delivered",
                node,
                {
                    "count": len(wakeups),
                    "events": [str(item.get("event") or "") for item in wakeups],
                },
            )
        # 钩子的 additionalContext：压缩之后再追加，避免刚收到就被折进摘要；
        # 只进这一次调用，不写回 state，避免同一条外部信息在历史里反复出现。
        # 进展提醒走和钩子同一条通道：只进这一次调用、不写回历史。
        # 放在 drain 之前，两类系统侧输入合成一条消息，不各占一段。
        for text in self.progress.advise(step):
            self.hook_context.append({"event": "progress.nudge", "tool": "", "text": text})
        hook_notes = self.drain_hook_context()
        if hook_notes:
            note_block = render_hook_context(hook_notes)
            compacted = [*compacted, authored({"role": "system", "content": note_block}, self.run_id)]
            await self.recorder.add(
                "hook.context_injected",
                node,
                {
                    "chars": len(note_block),
                    "sources": [
                        {"event": item.get("event") or "", "tool": item.get("tool") or ""}
                        for item in hook_notes
                    ],
                },
            )
        # 后台子代理结束是系统事件，不是"模型得自己想起来去轮询"的东西：在这一次
        # 模型调用前注入，每个句柄只投递一次。对齐 Claude Code 的 Agent 语义。
        runner = getattr(self.context, "subagent_runner", None)
        notifications = runner.drain_notifications() if runner is not None else []
        if notifications:
            note_block = render_subagent_notifications(notifications)
            compacted = [*compacted, authored({"role": "system", "content": note_block}, self.run_id)]
            await self.recorder.add(
                "subagent.notification",
                node,
                {
                    "chars": len(note_block),
                    "agents": [
                        {
                            "agent_id": item.get("agent_id") or "",
                            "agent_path": item.get("agent_path") or "",
                            "status": item.get("status") or "",
                            "ok": bool(item.get("ok")),
                        }
                        for item in notifications
                    ],
                },
            )
        if report.micro.applied:
            # 第一层：确定性裁剪。不花模型钱，但要能解释"为什么这一步省了 token"。
            await self.recorder.add("context.microcompacted", node, report.as_dict())
        # 后台命令结束同理：run_shell(run_in_background=true) 跑完的那一刻，模型往往正在
        # 做别的事。不轮询、不 sleep，由系统在这一次调用前告知；输出仍用 task_output 取。
        shell_notes = shell_tasks.drain_notifications(str(getattr(self.context, "task_id", "") or ""))
        if shell_notes:
            note_block = render_shell_notifications(shell_notes)
            compacted = [*compacted, authored({"role": "system", "content": note_block}, self.run_id)]
            await self.recorder.add(
                "shell.notification",
                node,
                {
                    "chars": len(note_block),
                    "shells": [
                        {
                            "shell_id": item.get("shell_id") or "",
                            "status": item.get("status") or "",
                            "exit_code": item.get("exit_code"),
                        }
                        for item in shell_notes
                    ],
                },
            )
        # monitor 的事件也是系统事件：命令每输出一行就投递一条，模型在等用户或做别的事时
        # 也会收到。每次调用最多投一屏，结束只在最后一条事件里说一次。
        monitor_notes = shell_tasks.drain_monitor_events(
            str(getattr(self.context, "task_id", "") or "")
        )
        if monitor_notes:
            note_block = render_monitor_notifications(monitor_notes)
            compacted = [*compacted, authored({"role": "system", "content": note_block}, self.run_id)]
            await self.recorder.add(
                "monitor.notification",
                node,
                {
                    "chars": len(note_block),
                    "monitors": [
                        {
                            "monitor_id": item.get("monitor_id") or "",
                            "status": item.get("status") or "",
                            "events": len(item.get("events") or []),
                            "dropped": item.get("dropped") or 0,
                            "from_offset": item.get("from_offset"),
                            "to_offset": item.get("to_offset"),
                            "pending": item.get("pending") or 0,
                            "ended": bool(item.get("ended")),
                        }
                        for item in monitor_notes
                    ],
                },
            )
        # 工作流结束同样是系统事件：脚本在后台跑，模型不会盯着它。每个运行只通知一次；
        # 结论仍用 task_output 取，通知里只放足以判断成败的骨架。
        workflow_notes = workflow_module.drain_notifications(
            str(getattr(self.context, "task_id", "") or "")
        )
        if workflow_notes:
            note_block = render_workflow_notifications(workflow_notes)
            compacted = [*compacted, authored({"role": "system", "content": note_block}, self.run_id)]
            await self.recorder.add(
                "workflow.notification",
                node,
                {
                    "chars": len(note_block),
                    "workflows": [
                        {
                            "workflow_id": item.get("workflow_id") or "",
                            "name": item.get("name") or "",
                            "status": item.get("status") or "",
                            "ok": bool(item.get("ok")),
                            "agents": item.get("agents") or 0,
                            "cached": item.get("cached") or 0,
                        }
                        for item in workflow_notes
                    ],
                },
            )
        if report.folded or self.compactor.covered > covered_before:
            window = self.compactor.open_window()
            await self.recorder.add(
                "context.compacted",
                node,
                {
                    **report.as_dict(),
                    "folded": report.folded or (self.compactor.covered - covered_before),
                    **window,
                    # 替换后的历史逐条指认 + 这次丢掉/新增了什么（对标 §4.1 的 replacement_history）。
                    "replacement": replacement_record(
                        messages,
                        compacted,
                        summary_text=self.compactor.summary,
                        handoff_text=handoff_block,
                        retention=self.compactor.retention,
                        window_number=window["window_number"],
                    ),
                    "compaction_response_id": self.compaction_response_id,
                    # 审阅侧的轨迹（对标 §4.1 的 guardian_history）：压缩把模型的历史折掉了，
                    # 审阅人本来看得见几条、当时是在哪个窗口与哪套模式下审的，得另外记一遍。
                    "guardian_history": guardian_trail(
                        messages,
                        compacted,
                        reviews=await guardian_reviews_for(self),
                        in_effect={
                            "window_tokens": int(self.compactor.context_window or 0),
                            "approval_mode": self.permission_mode,
                            "guardian_mode": getattr(self.guardian, "mode", "") or "",
                        },
                    ),
                },
            )
            # post_compact 钩子：两家都有同名事件，压缩后是最需要外部记账/上报的时刻
            hook_results = await self.hooks.run("post_compact", "", report.as_dict())
            if hook_results:
                await self.recorder.add(
                    "hook.completed",
                    node,
                    {"event": "post_compact", "results": [item.as_dict() for item in hook_results]},
                )
        await self.recorder.add("context.measured", node, report.as_dict())
        # 本轮 effort 裁决：一轮只算一次，之后每步复用。关键词升档、模型封顶、
        # thinking 关断回落都在这里定清；提醒注入本轮上下文、告警只记一次。
        first_effort = self._resolve_turn_effort(compacted)
        if first_effort and self.effort_warning:
            await self.recorder.add(
                "effort.warning",
                node,
                {"warning": self.effort_warning, "requested": self.turn_effort},
            )
        if self.effort_reminder:
            compacted = [
                *compacted,
                authored({"role": "system", "content": self.effort_reminder}, self.run_id),
            ]
        # 压缩刚发生：把计划文件的内容重新贴回来。摘要是"记得住结论、记不住路径"的
        # 形状——第 3 步要改哪个文件，压缩前在上下文里，压缩后只剩一句"按计划推进"。
        # 计划文件存在的意义之一就是这个：它比摘要更记得住细节。
        if report.folded or self.compactor.covered > covered_before:
            plan_text = plan_mode.read_plan(self.context.root, self.context.task_id)
            if plan_text:
                policy = getattr(self.context, "permissions", None)
                relpath = str(getattr(policy, "plan_file", "") or "") or plan_mode.plan_relpath(
                    self.context.task_id
                )
                compacted = [
                    *compacted,
                    authored(
                        {
                            "role": "system",
                            "content": plan_mode.plan_reference(relpath, plan_text),
                        },
                        self.run_id,
                    ),
                ]
        # 计划模式 / 刚退出计划 / 待办久未更新：对话侧提醒。位置必须在压缩与真正
        # 发请求之间——它说的是"这一刻的约束"，被折进摘要就等于没说过。
        for note in turn_reminders(self, compacted):
            compacted = [
                *compacted,
                authored({"role": "system", "content": note}, self.run_id),
            ]
        chat = [
            ChatMessage(
                role=item["role"],
                content=item.get("content", ""),
                tool_call_id=item.get("tool_call_id"),
                tool_calls=item.get("tool_calls") or [],
                # read_file 读到图片时，那条附图消息就靠这里过河。四家供应商的
                # 差异在各自 payload 里消化（见 models/base.openai_content）。
                images=[img for img in (item.get("images") or ()) if isinstance(img, dict)],
            )
            for item in compacted
        ]
        # 图片在这一步挂上，不进 state（理由见 AgentSession.vision_images）。
        attach_vision_images(chat, self.vision_images)
        started = time.perf_counter()
        # 工具表跟着档位走。这里放在压缩之后、真正发请求之前：可见工具数会改变
        # 上下文体积，但改的是"下发的 schema"，不是已经算好的对话 token。
        await self._scope_tools(node, tier)
        specs = filter_specs_by_turn_state(
            self.gateway.specs(), getattr(self.context, "turn_state", {}) or {}
        )
        # 上下文账单：首步与每五步记一次（每步都记只是把同一份数字刷屏）。
        # 它回答的是"这次调用里，工具说明 / 历史 / 当前结果各占多少"——
        # 三者的省法完全不同，混成一个 token 总数就只能得出"太大了"。
        if step == 0 or step % 5 == 0:
            await self.recorder.add(
                "context.breakdown", node, breakdown(chat, specs)
            )
        # 两条恢复共用这一个循环，因为它们改的是同一件事的两侧：预算给多少、
        # 写不完怎么办。放在这里而不是适配器内部，是因为它要发**新的一次请求**，
        # 必须复用同一套 429/瞬时/退路闸门与台账，而不是在底层另开一条路。
        budget_recoveries = 0
        nudges = 0
        # 工具参数被切：先放一次预算，再给几次「拆小重写」的机会。
        # 两个计数分开，是因为它们改的是不同的东西（预算 vs 问法），
        # 混在一起会把「已经放大过一次」误算成「拆小机会也用掉了」。
        tool_args_budget_recoveries = 0
        tool_args_split_recoveries = 0
        # 供应商先于我们的水位判定拒了"上下文太长"时，只给一次补救机会。
        # 再拒就说明单条消息本身就超窗，裁历史也没用。
        context_recoveries = 0
        carried: list[str] = []
        # 续写要基于「原始对话」重建，而不是在上一次续写的对话上再叠：
        # 叠下去每接一段就多一对 assistant/user，几段之后模型看到的是
        # 一串碎片，而且上下文白白变长。这里只保留一条 assistant（到目前为止
        # 的全部正文）加一条续写指令。
        base_chat = chat
        try:
            while True:
                try:
                    response = await self._call_adapter(
                        adapter, specs, chat, node, role,
                        effort=self._step_effort(node), thinking=self._thinking_payload(adapter),
                        model=str(getattr(self.context, "turn_state", {}).get("skill_model", "") or ""),
                    )
                except ModelError as error:
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    # 失败的调用也要进账：一次任务里"发了多少次请求、有多少次根本没花 token"
                    # 只能从这条记录看出来，省略它就把故障也一起省略了。
                    await self._record_usage(node, "", Usage(), latency_ms, "error", role=role)
                    # 工具参数被输出上限切在半截。这是「输出预算不够」的一种，
                    # 但比 model_stream_empty 多一步：参数里已经烧掉了大半预算，
                    # 先放大一次让这份内容有机会写完；放大到模型上限还没用，
                    # 就明确要求模型拆成多次小写入——原样重发同一个超长参数
                    # 只会再切一次（真机 a69c01d2 连发 6 次），已在
                    # _transient_may_retry 里堵死。
                    if error.code == "model_stream_truncated":
                        if tool_args_budget_recoveries < MAX_BUDGET_RECOVERIES:
                            tool_args_budget_recoveries += 1
                            if await self._grow_budget(
                                adapter, error, node, role, tool_args_budget_recoveries
                            ):
                                await self.recorder.add(
                                    "model.tool_args_budget_raised",
                                    node,
                                    {
                                        "attempt": tool_args_budget_recoveries,
                                        "reason": error.message,
                                        "role": role,
                                    },
                                )
                                continue
                        if tool_args_split_recoveries < MAX_TOOL_ARGS_SPLIT_RECOVERIES:
                            tool_args_split_recoveries += 1
                            chat = [*base_chat, ChatMessage(role="user", content=TRUNCATED_TOOL_ARGS_PROMPT)]
                            await self.recorder.add(
                                "model.tool_args_split_hint",
                                node,
                                {
                                    "attempt": tool_args_split_recoveries,
                                    "max_attempts": MAX_TOOL_ARGS_SPLIT_RECOVERIES,
                                    "reason": error.message,
                                    "role": role,
                                },
                            )
                            continue
                        # 放大 + 拆小都没救回来：给一句能据以行动的失败，
                        # 不再让裸 ModelError 冒到路由变成 HTTP 500。
                        ceiling = output_ceiling(adapter.config.model)
                        raise ModelError(
                            "model_tool_args_exhausted",
                            f"写入的内容超过一次输出上限（{ceiling} token），已放大预算并提示分块 "
                            f"{MAX_TOOL_ARGS_SPLIT_RECOVERIES} 次仍写不完；"
                            "请把这份内容拆成多次小写入，或换输出上限更大的模型。",
                            finish_reason=error.finish_reason,
                        ) from error
                    if _output_budget_exhausted(error):
                        if budget_recoveries < MAX_BUDGET_RECOVERIES:
                            budget_recoveries += 1
                            if await self._grow_budget(adapter, error, node, role, budget_recoveries):
                                # 预算变了，思考上限必须跟着重算（budget ≤ max_tokens-1）。
                                continue
                        # 放大到头还是空：把根因换成可行动的说明，别让用户去查网络。
                        raise _budget_exhausted_error(error, adapter) from error
                    # 不是预算问题、而是这一轮压根没开口：催一句比重发同一句有效。
                    # 重发同一句等于让模型把同一段思考再走一遍，结果还是空。
                    if _blank_stream_without_reasoning(error) and nudges < MAX_THINKING_NUDGES:
                        nudges += 1
                        chat = _with_thinking_nudge(base_chat)
                        await self.recorder.add(
                            "model.thinking_only",
                            node,
                            {
                                "attempt": nudges,
                                "max_attempts": MAX_THINKING_NUDGES,
                                "finish_reason": error.finish_reason,
                                "reasoning_events": error.reasoning_events,
                                "role": role,
                            },
                        )
                        continue
                    # 上下文硬超限：我们的水位判定还没到，供应商先拒了（400 context_length）。
                    # 换模型、换说法都没用，只能把历史裁短再问一次。这里**不**再走
                    # "摘要压缩"——摘要本身也是一次模型请求，同一份超长上下文发过去
                    # 大概率还是 400，等于把一次失败变成两次。直接裁掉前半段非 system
                    # 消息，保证这一轮还能继续；裁了什么记进事件，事后再看得到。
                    if getattr(error, "code", "") == "context_overflow" and context_recoveries < 1:
                        context_recoveries += 1
                        systems = [item for item in chat if getattr(item, "role", "") == "system"]
                        body = [item for item in chat if getattr(item, "role", "") != "system"]
                        dropped = len(body) // 2 if len(body) > 2 else 0
                        if dropped:
                            chat = systems + body[dropped:]
                            base_chat = chat
                            await self.recorder.add(
                                "context.overflow_trimmed",
                                node,
                                {
                                    "dropped_messages": dropped,
                                    "kept_messages": len(chat),
                                    "reason": "供应商拒绝：上下文超出模型窗口",
                                },
                            )
                            continue
                        # 只有 1-2 条还能超窗：这是单条消息本身太长，裁历史救不了。
                        raise
                    raise
                # 这一段是这次新写的，carried 里存的就是它；拼接口径在 _join_continuation。
                segment = response.text
                if carried:
                    response = _join_continuation(carried, response)
                if len(carried) < MAX_CONTINUATIONS and _continuation_wanted(response):
                    carried.append(segment)
                    chat = _with_continuation(base_chat, response.text)
                    await self.recorder.add(
                        "model.continuation",
                        node,
                        {
                            "attempt": len(carried),
                            "chars_so_far": len(response.text),
                            "finish_reason": response.finish_reason,
                            "role": role,
                            "max_attempts": MAX_CONTINUATIONS,
                        },
                    )
                    continue
                if carried and _continuation_wanted(response):
                    # 接到上限还是被切：正文给用户，但必须留下"它是残缺的"这个事实，
                    # 否则下游会把半截话当成完整交付。
                    await self.recorder.add(
                        "model.continuation_exhausted",
                        node,
                        {"attempts": len(carried), "chars": len(response.text), "role": role},
                    )
                # 有些通道（Responses / Anthropic）在「只想了、没说」时返回的是
                # 正常收尾的空响应，不抛错。这一支就是为它们准备的。
                if not carried and nudges < MAX_THINKING_NUDGES and _thinking_nudge_wanted(response):
                    nudges += 1
                    chat = _with_thinking_nudge(base_chat)
                    await self.recorder.add(
                        "model.thinking_only",
                        node,
                        {
                            "attempt": nudges,
                            "max_attempts": MAX_THINKING_NUDGES,
                            "finish_reason": response.finish_reason,
                            "reasoning_chars": response.reasoning_chars,
                            "role": role,
                        },
                    )
                    continue
                break
        finally:
            # 临时预算挂在共享的适配器实例上，漏出去会让下一个任务用着上一轮的值，
            # 而且台账里看不出是它。必须无条件复位。
            adapter.max_tokens_override = 0
        usage = response.usage
        # 用真实 prompt_tokens 校准估算器：水位要按模型的说法算，不能只信字符启发式
        self.compactor.observe(usage.prompt_tokens, report.tokens_after)
        selected_provider = str(getattr(adapter, "last_provider", adapter.config.name))
        latency_ms = int((time.perf_counter() - started) * 1000)
        if selected_provider != adapter.config.name:
            await self.recorder.add(
                "model.fallback",
                node,
                {"role": role, "from": adapter.config.name, "to": selected_provider},
            )
            # 主用这一笔失败了也要单独入账（§4.3「每次调用单独记录」）：它确实发过
            # 一次请求、花了时间，只是没拿到 usage。全零 + error 是事实，不是免费。
            await self._record_usage(
                node,
                adapter.config.model,
                Usage(),
                latency_ms,
                "error",
                role=role,
                provider=adapter.config.name,
            )
        await self._record_usage(
            node,
            response.model,
            usage,
            latency_ms,
            "ok",
            role=role,
            provider=selected_provider,
            response_id=response.response_id,
        )
        return response, accumulate_usage(usage)

    async def _make_relay(self, node: str) -> OutputRelay:
        """构造流式输出的攒批器，挂上 MessageDisplay 钩子（#306）。

        钩子每帧展示前跑一次：给 displayContent 就替换展示文本，不给/失败就
        照原样。仅展示层——落库消息与模型上下文不受影响。没有 message_display
        钩子时返回不挂回调的 relay，_flush 走纯发布路径。
        """
        async def display_hook(payload: dict) -> str:
            results = await self.hooks.run("message_display", node, payload)
            for result in results:
                if result.display_content:
                    return result.display_content
            return ""

        has_hook = bool(self.hooks and self.hooks.hooks.get("message_display"))
        return OutputRelay(
            self.context.task_id, node, display_hook=display_hook if has_hook else None
        )

    async def _call_adapter(
        self,
        adapter: ModelAdapter,
        specs: list,
        chat: list[ChatMessage],
        node: str,
        role: str,
        *,
        effort: str = "",
        thinking: dict | None = None,
        model: str = "",
    ) -> Any:
        """一次模型调用。开关打开时走流式，流式不可用时自动退回非流式。

        退路的边界只有一条：**已经收到文字之后不再退**。那时再跑一次会让用户看到
        两遍输出，而且流里报的错（内容审核、上下文超长）重跑一次还是同样的错。

        第二条边界是这次实测补上的（#53 步骤 73/74）：供应商**明说**"现在不行"
        （429 限流、5xx 过载、超时不答）时，把同一番话换个说法再说一遍不会改变结果，
        只会让请求翻倍、让用户多等一整轮。退路只在"问法本身被拒"时才有意义。

        429 与它们不同（#56）：它说的是"现在别问"，主流客户端会退避后再问。
        这里给两次机会，等待取指数退避与供应商 `Retry-After` 的较大者（#57，
        30s 封顶），两次都还是 429 才把失败交回调用方；已经出过字的流一次都不重试，
        否则用户会看到两遍开头。压缩那一路（`_invoke_with_retry`）复用同一道闸门。
        """
        # 上一轮的提前量到这里已经全部消费完；剩下的是没走到执行的调用，取消掉。
        _clear_speculation(self)
        if not self.stream_output:
            return await self._call_non_stream(
                adapter, specs, chat, node, role, effort=effort, thinking=thinking, model=model
            )

        retries = 0
        transient = 0
        while True:
            # 上一次尝试如果失败，它产出的提前量不属于这份最终响应；重试前丢掉。
            _clear_speculation(self)
            relay = await self._make_relay(node)
            effects_before = self.tool_effects

            async def _on_tool_call(call: dict) -> None:
                # 回调在流里被逐条调用，只能做调度：真正的等待留在执行节点。
                # 推测是加速层，任何异常都不能反过来打断模型调用。
                try:
                    await _start_speculation(self, call)
                except Exception:  # noqa: BLE001
                    _clear_speculation(self)

            try:
                response = await adapter.bind_tools_stream(
                    specs,
                    chat,
                    on_delta=relay,
                    on_tool_call=_on_tool_call,
                    effort=effort,
                    thinking=thinking,
                    model=model,
                )
            except ModelError as error:
                if relay.chunks:
                    await relay.close()
                    raise
                if _rate_limit_may_retry(error, retries):
                    retries += 1
                    await self._record_rate_limit_retry(node, role, retries, error)
                    await asyncio.sleep(_rate_limit_delay(retries, error.retry_after))
                    continue
                if _transient_may_retry(error, transient, effects_before, self.tool_effects):
                    transient += 1
                    await self._record_transient_retry(node, role, transient, error)
                    await asyncio.sleep(_transient_delay(transient))
                    continue
                if not _fallback_can_help(error):
                    # 有意不退也要留一行：只写"没有退路事件"与"这里本来不需要退"是两回事，
                    # 前者在证据包里读不出是谁的决定。
                    await self.recorder.add(
                        "model.stream_fallback_skipped",
                        node,
                        {"reason": error.message, "code": error.code, "status": error.status, "role": role,
                         "reasoning_events": error.reasoning_events,
                         "reasoning_chars": error.reasoning_chars},
                    )
                    raise
                # 有的网关不认 stream、有的中间层会吃掉 event-stream：这时一行都解析不出来。
                # 退回一次性调用——慢一点，但结果是可信的。退路带自己的总时限：
                # 长跑实例把 BLANK_MODEL_TIMEOUT_SECONDS 调大时，退路不能跟着一起变长。
                budget = _fallback_budget(adapter.config.timeout_seconds)
                await self.recorder.add(
                    "model.stream_fallback",
                    node,
                    {"reason": error.message, "code": error.code, "status": error.status, "role": role,
                     "budget_ms": int(budget * 1000)},
                )
                return await self._call_non_stream(
                    adapter, specs, chat, node, role, effort=effort, thinking=thinking, model=model,
                    budget_seconds=budget,
                )
            except httpx.HTTPError as error:
                if relay.chunks:
                    await relay.close()
                    raise
                budget = _fallback_budget(adapter.config.timeout_seconds)
                await self.recorder.add(
                    "model.stream_fallback",
                    node,
                    {"reason": f"{error.__class__.__name__}：{error}", "code": "stream_transport", "status": 0,
                     "role": role, "budget_ms": int(budget * 1000)},
                )
                return await self._call_non_stream(
                    adapter, specs, chat, node, role, effort=effort, thinking=thinking, model=model,
                    budget_seconds=budget,
                )
            await relay.close()
            if relay.chunks:
                # 一条持久事件记清楚"这次确实流了、首字多久"。stream_output 要不要留着，
                # 判断依据就是这些数字，而不是感觉。
                await self.recorder.add(
                    "model.streamed", node, {**relay.metrics(), "model": response.model, "role": role}
                )
            return response

    async def _call_non_stream(
        self,
        adapter: ModelAdapter,
        specs: list,
        chat: list[ChatMessage],
        node: str,
        role: str,
        *,
        effort: str = "",
        thinking: dict | None = None,
        model: str = "",
        budget_seconds: float | None = None,
    ) -> Any:
        """整包调用（开关关着或流式退路）同样按 429 退避重试，超时/断网也重试。

        ``budget_seconds`` 只由空流退路传入：它是这次退路的总墙钟上限，与适配器
        自己的读超时无关（网关间歇性发心跳时，读超时永远不会触发）。到点即失败，
        不再走瞬时重试——同一端点刚已经挂满整个退路预算，原样再问只会更久。
        """
        retries = 0
        transient = 0
        while True:
            effects_before = self.tool_effects
            try:
                call = adapter.bind_tools(
                    specs, chat, effort=effort, thinking=thinking, model=model
                )
                if budget_seconds:
                    return await asyncio.wait_for(call, timeout=budget_seconds)
                return await call
            except asyncio.TimeoutError:
                raise ModelError(
                    "model_fallback_timeout",
                    f"空流退路的整包调用 {budget_seconds:.0f}s 内没有返回，已停止本轮",
                    retryable=False,
                ) from None
            except ModelError as error:
                if _rate_limit_may_retry(error, retries):
                    retries += 1
                    await self._record_rate_limit_retry(node, role, retries, error)
                    await asyncio.sleep(_rate_limit_delay(retries, error.retry_after))
                    continue
                if _transient_may_retry(error, transient, effects_before, self.tool_effects):
                    transient += 1
                    await self._record_transient_retry(node, role, transient, error)
                    await asyncio.sleep(_transient_delay(transient))
                    continue
                raise

    async def _invoke_with_retry(self, chat: list[ChatMessage], *, node: str, role: str) -> Any:
        """不经 call_model 的单笔调用（压缩）也按 429 退避，口径与正文调用相同。"""
        retries = 0
        transient = 0
        while True:
            effects_before = self.tool_effects
            try:
                return await self.adapter.invoke(chat)
            except ModelError as error:
                if _rate_limit_may_retry(error, retries):
                    retries += 1
                    await self._record_rate_limit_retry(node, role, retries, error)
                    await asyncio.sleep(_rate_limit_delay(retries, error.retry_after))
                    continue
                if _transient_may_retry(error, transient, effects_before, self.tool_effects):
                    transient += 1
                    await self._record_transient_retry(node, role, transient, error)
                    await asyncio.sleep(_transient_delay(transient))
                    continue
                raise

    async def _record_rate_limit_retry(
        self, node: str, role: str, attempt: int, error: ModelError
    ) -> None:
        await self.recorder.add(
            "model.rate_limit_retry",
            node,
            {
                "attempt": attempt,
                "status": error.status,
                "wait_ms": int(_rate_limit_delay(attempt, error.retry_after) * 1000),
                "retry_after_ms": int(max(0.0, error.retry_after) * 1000),
                "max_retries": RATE_LIMIT_RETRIES,
                "role": role,
            },
        )
        # 被 429 退回去的那一次同样是一次真实请求：不进台账，事后就看不出
        # "这个任务多花了三次调用"是限流还是模型在思考。
        await self._record_usage(
            node, "", Usage(), 0, "error", role=role, provider=self.provider_name or ""
        )

    async def _record_transient_retry(
        self, node: str, role: str, attempt: int, error: ModelError
    ) -> None:
        """超时/断网重试也要留痕：只写"重试了"而不写"重试了几次、隔多久"，
        事后就分不清"模型慢"和"网络抖"。
        """
        code = error.code or "model_error"
        if code == "model_timeout":
            metrics.inc(metrics.MODEL_TIMEOUT, **{"provider": self.provider_name or "unknown"})
        elif code == "model_unreachable":
            metrics.inc(metrics.MODEL_UNREACHABLE, **{"provider": self.provider_name or "unknown"})
        metrics.inc(metrics.MODEL_RETRY, **{"code": code})
        await self.recorder.add(
            "model.transient_retry",
            node,
            {
                "attempt": attempt,
                "code": code,
                "status": error.status,
                "wait_ms": int(_transient_delay(attempt) * 1000),
                "max_retries": TRANSIENT_RETRIES,
                "role": role,
                "provider": self.provider_name,
            },
        )
        # 这一次尝试也要在用量台账里占一行：重试成功时最终只有成功那笔有数字，
        # 事后读账就看不见"这一轮其实调用了两次"。失败尝试拿不到 usage，
        # 记为全零 + error + source=unknown——0 是"没拿到"而不是"免费"。
        await self._record_usage(
            node, "", Usage(), 0, "error", role=role, provider=self.provider_name or ""
        )

    async def record_usage(
        self, node: str, model: str, usage: Usage, latency_ms: int, status: str, *, role: str = "coder"
    ) -> None:
        await self._record_usage(node, model, usage, latency_ms, status, role=role)

    async def _record_usage(
        self,
        node: str,
        model: str,
        usage: Usage,
        latency_ms: int,
        status: str,
        *,
        role: str = "coder",
        provider: str = "",
        response_id: str = "",
    ) -> None:
        self.turn_usage = await account_call(
            session_factory=self.session_factory,
            recorder=self.recorder,
            task_id=self.context.task_id,
            trace_id=self.trace_id,
            provider_id=self.provider_id,
            provider_name=self.provider_name,
            node=node,
            role=role,
            depth=self.depth,
            agent_path=self.agent_path,
            model=model,
            provider=provider,
            usage=usage,
            latency_ms=latency_ms,
            status=status,
            response_id=response_id,
            turn=self.turn_usage,
            role_provider_ids=self.role_provider_ids,
            run_id=self.run_id,
            origin_run_id=self.origin_run_id,
            parent_thread_id=self.parent_trace_id,
            root_thread_id=self.root_thread_id,
            sandbox_mode=self.sandbox_tier,
        )
