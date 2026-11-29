"""计划节点：判意图、拆步骤、只读边界与快照。

从 graph.py 抽出；图通过 nodes.plan 导入。
"""

from __future__ import annotations

from blank_api.limits import READONLY_MAX_STEPS
from blank_api.services.agent.chat_history import _last_user_text
from blank_api.services.agent.directives import READONLY_TOOLS, READ_ONLY, directive_mode
from blank_api.services.agent.intent import (
    INTENT_ACT,
    INTENT_ADVISE,
    INTENT_ANSWER,
    INTENT_INSTRUCTION,
    derive_answer_fallback,
    demands_action,
    guess_intent,
    normalize_answer,
    parse_intent,
    unwrap_goal,
)
from blank_api.services.agent.parsing import _parse_plan, _plan_is_really_answer
from blank_api.services.agent.planner import build_plan
from blank_api.services.agent.reminders import tool_call_name
from blank_api.services.agent.scenarios import (
    REFUSAL_TEXT,
    needs_write,
    resolve as resolve_scenario,
)
from blank_api.services.agent.session import AgentSession
from blank_api.services.agent.state import AgentState
from blank_api.services.agent.usage import merge_usage
from blank_api.services.plan import normalize_goal, normalize_steps


async def create_plan_node(state: AgentState, session: AgentSession) -> AgentState:
    """第一步只做两件事：判意图、拆步骤。

    判成 ``answer`` 就当场答完走人（一次模型调用，不进工具循环、不跑审查），
    判成 ``act`` 才把步骤交给执行节点。之前这里让模型"边勘察边给计划"，
    结果是简单问题也要跑一整轮工具，回复里塞满过程描述。
    """
    node = "create_plan"
    # 这个节点没有入边跳转（START 直接进来），所以不落 agent.transition：
    # "为什么开始这一轮"是用户那句话本身，记一条空的跳转只会污染时间线。
    await session.recorder.add("node.started", node, {"task_id": state.get("task_id", "")})
    # 纯聊天：没有工作目录，也没有任何工具。一次模型调用直接作答，不拆计划、
    # 不拍快照、不进校验/修复回路。边界由 runtime 清空工具表来兜底，
    # 这里只负责把这一轮走成答案而不是执行任务。
    if getattr(session, "chat_only", False) or getattr(session, "no_tools", False):
        result = await session.ask(state, "", node)
        text = normalize_answer(result["text"]) or "这一轮没有生成可见回答。"
        await session.recorder.add("chat.answered", node, {"chars": len(text), "no_tools": True})
        return {
            "messages": result["messages"],
            "plan": [],
            "plan_steps": [],
            "summary": text,
            "usage": merge_usage(state.get("usage") or {}, result["usage"]),
            "pending": [],
            "status": "running",
            "direct_answer": True,
        }
    # 新一轮开始：清掉上一轮的 effort 裁决缓存。effort 是「这一轮」的属性，
    # 上一轮的 ultrathink 不能顺延到这一轮——否则用户换一句普通提问也会被抬到 xhigh。
    session.turn_effort = ""
    session.effort_reminder = ""
    session.effort_warning = ""
    # 上下文上那一份也要清：否则上一轮的档位会留在工具层，本轮第一个加载的
    # Skill 正文会拿到上一轮的 ${CLAUDE_EFFORT}。
    session.context.turn_state.pop("effort", None)
    goal = _last_user_text(state) or session.goal
    # 判意图只用用户原话。界面拼进来的「执行规则 / 你处于开发场景」本身就是
    # 「读取代码、修改文件、跑测试」，拿它判意图等于先设好结论再判。
    raw_goal = unwrap_goal(goal)
    quick = guess_intent(raw_goal)
    # Chat Supervisor（v165 §2）：会话层已经判过这条消息是「上一目标的补充」。
    # 这类话常常没有动作词（「这个问题还没解决」），只看原话会被判成闲聊、
    # 一次调用答完就收工，用户只能再催一次。这里把监督者的结构化判定折进
    # 系统预判——追加的是系统提示，用户原话一个字都不改。
    from blank_api.services.agent.supervisor import execution_override

    supervisor_spec = getattr(session, "goal_spec", None) or {}
    override = execution_override(
        supervisor_spec.get("supervisor") if isinstance(supervisor_spec, dict) else None,
        quick,
    )
    if override:
        quick = override
    # 用户明确说「不要修改/不要执行」：这是硬边界，先于模型判定把只读开关打开。
    # 只靠提示词里写一句「intent 必须是 advise」不够——真机里模型仍会判成 act，
    # 一旦判成就拿回全部写工具。这里先收紧，模型再判 act 也执行不了写操作。
    hard_directive = directive_mode(raw_goal)
    if hard_directive == READ_ONLY:
        # 只读执行不是“征求意见”：用户可能就是要列目录、查事实。intent 仍走
        # act，但 readonly 硬闸门会把写/执行工具全部拒掉，交付也走正常总结。
        quick = INTENT_ACT
        session.readonly = True
        session.max_steps = min(session.max_steps, READONLY_MAX_STEPS)
    # 只要文件/目录清单：只列路径，不读内容。工具表已经收窄，这里把
    # 意图钉成 act（列目录是执行动作），避免模型一次问答直接编。
    list_only_task = bool(getattr(session, "list_only", False))
    if list_only_task:
        quick = INTENT_ACT
        session.readonly = True
        session.max_steps = min(session.max_steps, READONLY_MAX_STEPS)
    prompt = INTENT_INSTRUCTION
    if hard_directive == READ_ONLY:
        prompt += (
            "\n注意：用户明确不要修改或执行；本轮 intent 仍为 act，但只能调用读工具，"
            "不能写文件、跑命令或调用会改变系统的工具。"
        )
    if list_only_task:
        prompt += (
            "\n注意：用户只要文件/目录清单。只调用 list_files 或 glob，"
            "不要读文件内容，不要分析用途；拿到路径后直接按 Markdown 列表回答。"
        )
    # 场景策略：日常场景不要求把简单任务拆成工程步骤；编程场景保持原有严格口径。
    if resolve_scenario(getattr(session, "scenario", "dev")).policy.planning == "general":
        prompt += (
            "\n当前是日常场景：简单任务可以直接做，不必为了凑步骤而拆细；"
            "只有多步骤任务才列计划。"
        )
    if raw_goal and raw_goal != goal.strip():
        # 规则能剥掉前缀，但模型看到的是整段消息，同样会被前缀带跑。明说一次。
        prompt += (
            "\n注意：上面消息开头的「执行规则 / 你处于…场景」是界面附带的固定前缀，"
            f"不是用户这次的要求。用户这次的原话是：{raw_goal[:400]}"
            "\n按这句原话判定 intent。"
        )
    if quick == INTENT_ANSWER:
        prompt += "\n系统预判：这句话不需要动工作区，intent 必须是 answer。"
    elif quick == INTENT_ADVISE:
        prompt += (
            "\n系统预判：这句话是在问你的判断。intent 必须是 advise，"
            "并在 steps 里写清要先只读查看哪几处，不要直接给没有依据的结论。"
        )
    elif quick == INTENT_ACT:
        prompt += "\n系统预判：这句话需要动工作区，intent 必须是 act。"
    result = await session.ask(state, prompt, node)
    parsed = parse_intent(result["text"])
    intent = parsed.get("intent") or ""
    steps = parsed.get("steps") or []
    answer = parsed.get("answer") or ""
    if result["tool_calls"]:
        # 模型跳过了格式直接开干：按 act 处理，工具调用原样带进执行节点。
        # 例外是征求意见类：只要它调的都是只读工具，就还是在调研，不是动手。
        only_read = all(tool_call_name(call) in READONLY_TOOLS for call in result["tool_calls"])
        if only_read and (quick == INTENT_ADVISE or intent == INTENT_ADVISE):
            intent = INTENT_ADVISE
        else:
            intent = INTENT_ACT
        steps = steps or _parse_plan(result["text"])
    if not intent:
        # 模型没给可解析的 JSON：先看规则预判，再按"有没有调工具 / 有没有给出编号步骤"判。
        # 只给计划不调工具是合法写法，这种情况要继续执行，不能当成回答。
        parsed_steps = _parse_plan(result["text"])
        if quick:
            intent = quick
        elif result["tool_calls"]:
            intent = INTENT_ACT
        elif parsed_steps and not _plan_is_really_answer(parsed_steps, result["text"]):
            intent = INTENT_ACT
        else:
            intent = INTENT_ANSWER
        if intent == INTENT_ACT and not steps:
            steps = parsed_steps
    # 「为什么你不自己装呢」这类催办必须落到 act：判成 advise 会打开只读开关，
    # run_shell 连调都调不了——它连"去装"这一步都做不到，只能回一句「需要你装」。
    # 提示词管不住这一步（真实读数里模型先被判 answer、又自己改判 advise），
    # 所以规则兜底；能不能写仍由场景与权限决定，这里只拨意图。
    if intent != INTENT_ACT and demands_action(raw_goal):
        await session.recorder.add(
            "intent.overridden",
            node,
            {"from": intent or "direct", "to": INTENT_ACT, "goal": raw_goal[:200]},
        )
        intent = INTENT_ACT
    # 只读硬指令优先于上面的催办兜底：用户已经明确说「不要修改/执行」，
    # 模型判成 advise/answer 也要回到“只读执行”，否则会走成“给判断”而不是
    # 完成用户要的列举/查事实。执行节点会按 readonly 拒掉非读工具。
    if hard_directive == READ_ONLY and intent != INTENT_ACT:
        await session.recorder.add(
            "intent.overridden",
            node,
            {
                "from": intent or "direct",
                "to": INTENT_ACT,
                "reason": "read_only_directive",
                "goal": raw_goal[:200],
            },
        )
        intent = INTENT_ACT
        if not steps:
            steps = ["查看相关文件"]
    if list_only_task and intent != INTENT_ACT:
        await session.recorder.add(
            "intent.overridden",
            node,
            {
                "from": intent or "direct",
                "to": INTENT_ACT,
                "reason": "list_only",
                "goal": raw_goal[:200],
            },
        )
        intent = INTENT_ACT
        if not steps:
            steps = ["列出工作区文件"]
    if intent == INTENT_ANSWER and not answer:
        # 模型没在 answer 字段里给答案：交给 derive_answer_fallback 决定——
        # 自然语言原文可用就用，只吐了判定 JSON 就给简洁兜底，绝不返回原始协议 JSON。
        answer = derive_answer_fallback(intent, answer, result["text"])
    await session.recorder.add(
        "intent.classified",
        node,
        {"intent": intent, "note": (parsed.get("note") or goal)[:120], "steps": steps[:8]},
    )
    usage = merge_usage(state.get("usage") or {}, result["usage"])

    # 只读场景收到"要动手"的请求：明确说不做，并指路（v164 §3.2）。
    #
    # 写工具已经被场景禁掉了，但"模型看不见工具"不等于"用户知道为什么"。
    # 它手里没有能用的东西，就会顺着上文把上一轮的结果再讲一遍——用户看到的是
    # 答非所问，还以为模型坏了。这种情况不该交给模型自由发挥，直接给一句确定的话。
    # 老测试里的 _Session 是鸭子类型的替身，没有这个字段；真实 AgentSession 一定有。
    # 拿不到就按开发场景走，别让一个替身把整条判定链打断。
    scenario_obj = resolve_scenario(getattr(session, "scenario", "dev"))
    if intent == INTENT_ACT and not scenario_obj.allow_write:
        refusal = REFUSAL_TEXT.get(scenario_obj.key, "")
        if refusal and needs_write(raw_goal):
            await session.recorder.add(
                "scenario.refused",
                node,
                {
                    "scenario": scenario_obj.key,
                    "intent": intent,
                    "reason": "readonly_scenario",
                    "goal": raw_goal[:200],
                },
            )
            return {
                "messages": result["messages"],
                "plan": [],
                "plan_steps": [],
                "summary": refusal,
                "usage": usage,
                "pending": [],
                "status": "running",
                "direct_answer": True,
            }
        # 只读能做完的（看代码、查文件、讲思路、记一条偏好）：继续做，不整句拒掉。
        #
        # 这里**不**把整轮切成 readonly 工具集：写工具已由 excluded_tools 按场景摘掉，
        # 网关还有一层硬拒；而 memory_write 记的是用户偏好、不是工作区文件，
        # 一刀切会把「日常场景 + 选了记住」也砍掉（v164 全量回归里实测到的回归）。
        # 只保留步数上限：工具被禁之后别让模型空转到预算烧完。
        if session.max_steps > READONLY_MAX_STEPS:
            session.max_steps = min(session.max_steps, READONLY_MAX_STEPS)
            await session.recorder.add(
                "scenario.readonly_budget",
                node,
                {
                    "reason": f"{scenario_obj.label}场景不动工作区，收紧步数但不收紧记忆工具",
                    "max_steps": session.max_steps,
                    "steps": steps[:8],
                },
            )
        if not steps:
            steps = ["查看相关文件"]

    if intent == INTENT_ANSWER:
        text = normalize_answer(answer) or normalize_answer(result["text"])
        return {
            "messages": result["messages"],
            "plan": [],
            "plan_steps": [],
            "summary": text,
            "usage": usage,
            "pending": [],
            "status": "running",
            "direct_answer": True,
        }

    if intent == INTENT_ADVISE:
        # 只读调研。用户问的是「你怎么看」，所以既不能不看就答（那就成了正确的废话），
        # 也不能真动手改（他只是在问）。三件事一起做：
        #   - 不拍快照：这一路不会写工作区，大仓库下拍一次就是几十秒白等；
        #   - 收紧步数：看一眼相关处就该有判断，不该演变成一次勘察；
        #   - 打开只读开关：执行节点会把写类工具和命令全部拒掉。
        session.readonly = True
        session.max_steps = min(session.max_steps, READONLY_MAX_STEPS)
        if not steps:
            steps = ["查看相关代码"]
        await session.recorder.add(
            "readonly.started",
            node,
            {
                "reason": "用户在问判断，先只读看几处再答",
                "max_steps": session.max_steps,
                "steps": steps[:8],
            },
        )
        return {
            "messages": result["messages"],
            "plan": steps,
            "usage": usage,
            "pending": result["tool_calls"],
            "readonly": True,
            "status": "running",
            "direct_answer": False,
        }

    # 动作类任务：动手之前拍快照。放在这里而不是任务启动时，是因为这是
    # "知道要动工作区"的最早时刻——问答类走到上面那个 return 就结束了，不会拍。
    # 只读任务不会写工作区，拍整仓快照纯属浪费（大仓库几十秒）。
    if getattr(session, "readonly", False):
        await session.recorder.add("snapshot.skipped", node, {"reason": "readonly"})
    else:
        await session.ensure_snapshot(node)

    # 开局就把步骤转成结构化计划落进状态：后面 update_plan 才有"上一版"可以继承，
    # 收尾时也才有东西可落库——否则第一轮结束任务行上的 plan_steps 永远是空的。
    initial_steps = normalize_steps(steps) if steps else []
    initial_goal = normalize_goal({"objective": parsed.get("objective") or ""}, fallback=raw_goal)
    # 会话层写进 task.goal_spec 的 supervisor / goal_id / dispatch 是路由与溯源依据。
    # 计划节点只负责四个判据字段；直接返回 initial_goal 会把它们覆盖掉，
    # 收尾时 _finish 再写回任务行，goal_id 就永久丢了——目标与任务从此对不上。
    # 老测试里的 _Session 是鸭子类型替身，没有这个字段；真实 AgentSession 一定有。
    # 上面 execution_override 也是这么取的，两处必须一致。
    structured_goal = {**dict(getattr(session, "goal_spec", None) or {}), **initial_goal}
    manifest = build_plan(
        steps or [],
        goal_id=str(structured_goal.get("goal_id") or ""),
        scenario=str(getattr(session, "scenario", "") or "dev"),
        max_steps=int(getattr(session, "max_steps", 0) or 30),
        token_budget=int(getattr(session, "token_budget", 0) or 150_000),
    )
    if steps:
        await session.recorder.add(
            "plan.created", node, {"plan": steps, "text": result["text"][:2000], **manifest}
        )
    return {
        "messages": result["messages"],
        "snapshot_id": str(getattr(session, "snapshot_id", "") or ""),
        "plan": steps,
        "plan_steps": initial_steps,
        "plan_manifest": manifest,
        "milestones": [],
        "goal_spec": structured_goal,
        "usage": usage,
        "pending": result["tool_calls"],
        "status": "running",
        "direct_answer": False,
        # 只读硬指令：后续执行/校验节点必须沿用同一个边界，不能只看意图。
        "readonly": bool(getattr(session, "readonly", False)),
    }
