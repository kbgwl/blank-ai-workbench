"""图构建与路由：节点之间的跳转判据。

从 graph.py 抽出；graph 保留同名导入，旧调用路径不变。
"""

from __future__ import annotations

from functools import partial
from typing import Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from blank_api.services.agent import transition as transition_mod
from blank_api.services.agent.gates import MAX_REPAIR_ROUNDS
from blank_api.services.agent.nodes.execute import execute_action_node
from blank_api.services.agent.nodes.plan import create_plan_node
from blank_api.services.agent.nodes.review import review_result_node
from blank_api.services.agent.nodes.summarize import summarize_result_node
from blank_api.services.agent.nodes.validation import run_validation_node
from blank_api.services.agent.session import AgentSession
from blank_api.services.agent.state import AgentState

MAX_REVIEW_ROUNDS = 2


def route_after_plan(state: AgentState, session: AgentSession) -> str:
    if state.get("direct_answer"):
        return "summarize_result"
    return "execute_action"


def route_after_act(state: AgentState, session: AgentSession) -> str:
    if state.get("status") in ("cancelled", "paused") or state.get("error"):
        return "finish"
    # 只要清单：拿到第一次 list_files/glob 回执就够了，不必再让模型多跑一轮
    # “看看还缺什么”。收尾会用工具回执直接拼列表。
    if getattr(session, "list_only", False):
        for item in state.get("tool_results") or ():
            if not isinstance(item, dict) or not item.get("ok"):
                continue
            if str(item.get("tool") or "") in ("list_files", "glob"):
                return "summarize_result"
    # 环境缺口还没补：回执行节点真去装/找，而不是把「需要你装」当成交付。
    # 排在 pending 之前：两种都是"还有活没干"，原因写进事件里更清楚。
    if state.get("gap_continue"):
        return "execute_action"
    # 计划没执行完且还没动过工作区：回执行节点催它动手，不把计划当交付。
    if state.get("act_continue"):
        return "execute_action"
    if state.get("pending"):
        return "execute_action"
    return "run_validation"


def route_after_validation(state: AgentState, session: AgentSession) -> str:
    validation = state.get("validation") or {}
    # 只读调研没有交付物可审，也不该被拉去"审查+修复"——那会白跑一次模型调用，
    # 而且审查员看到没改文件，很可能要求它去改，正好违背用户"只是问问"的意思。
    if state.get("readonly") or session.readonly:
        return "summarize_result"
    # 预算耗尽后一般不能再修复，否则会在 validation ↔ execute 之间空转到递归上限。
    # 但「前端改了、没跑 browser_check」是交付缺陷，且修法通常只差一条命令/一个
    # 点击动作；保留**一次**预算外修复，避免 1.5M 预算刚好花完就把能交付的页面判死。
    # 只对 ui_check 失败生效，且 ui_repair_rounds 只允许 1 次；第二次仍按预算收尾。
    if state.get("budget_exhausted"):
        ui_failed = (
            str(validation.get("command") or "") == "ui_check"
            and str(validation.get("status") or "") == "failed"
        )
        if ui_failed and int(state.get("ui_repair_rounds") or 0) <= 1:
            return "execute_action"
        return "review_result"
    # 只读任务（问答、排查、看代码）没有交付物可审，直接总结；
    # 硬拉模型去"审查"只会拿到一段散文，被判成不可解析，然后白白修复三轮。
    if validation.get("status") == "skipped":
        return "summarize_result"
    # 「error」也是真失败的测试（run_tests 工具返回 error 而不是 failed）。
    # 以前漏了它：模型改坏了代码，验证报 error，路由直接去审查 -> 整轮判失败，
    # 用户只能自己再发一句「修一下」。这正是 v165 要消灭的「要一直催」。
    if validation.get("status") in ("failed", "timeout", "error") and int(
        state.get("repair_rounds") or 0
    ) <= MAX_REPAIR_ROUNDS:
        manifest = state.get("plan_manifest") or {}
        if manifest.get("exhausted") or manifest.get("no_new_evidence"):
            return "review_result"
        return "execute_action"
    return "review_result"


def route_after_review(state: AgentState, session: AgentSession) -> str:
    review = state.get("review") or {}
    if state.get("budget_exhausted"):
        return "summarize_result"
    # 审查本身也有次数上限。审查不通过会回到执行，执行不一定会产生新东西——
    # 只靠 repair_rounds 兜底时，一次"没结论的审查"就能把回路跑到预算耗尽。
    if int(state.get("review_rounds") or 0) >= MAX_REVIEW_ROUNDS:
        return "summarize_result"
    # 与验证回路共用同一份修复预算，避免两处各算 3 轮。
    if not review.get("approved") and int(state.get("repair_rounds") or 0) <= MAX_REPAIR_ROUNDS:
        return "execute_action"
    return "summarize_result"


def route_after_summarize(state: AgentState, session: AgentSession) -> str:
    # 交付前钩子拦了一次：回执行节点，让模型带着理由继续干（上游 Stop 阻断语义）。
    if state.get("stop_blocked"):
        return "execute_action"
    return "finish"


def edge(from_node: str, route, session: AgentSession) -> Callable[[AgentState], str]:
    """包一层路由：算出目标之后，顺手记一句"为什么跳"。

    语义上与原路由函数逐字等价（返回值就是它算的那个字符串），多出来的只有记账。
    记账放在这里、落事件放在目标节点的入口，是刻意的两段：
    路由函数是同步的，而写事件要等数据库；审批恢复时路由不会重跑，挂在节点入口
    才既不会漏记，也不会重复记。
    """

    def wrapped(state: AgentState) -> str:
        to = route(state)
        session.pending_transition = transition_mod.explain(
            from_node,
            to,
            state,
            readonly=bool(state.get("readonly") or session.readonly),
            max_repair=MAX_REPAIR_ROUNDS,
            max_review=MAX_REVIEW_ROUNDS,
        )
        return to

    return wrapped


def build_agent_graph(session: AgentSession, checkpointer: BaseCheckpointSaver | None = None):
    builder = StateGraph(AgentState)
    builder.add_node("create_plan", partial(create_plan_node, session=session))
    builder.add_node("execute_action", partial(execute_action_node, session=session))
    builder.add_node("run_validation", partial(run_validation_node, session=session))
    builder.add_node("review_result", partial(review_result_node, session=session))
    builder.add_node("summarize_result", partial(summarize_result_node, session=session))
    builder.add_edge(START, "create_plan")
    builder.add_conditional_edges(
        "create_plan",
        edge("create_plan", lambda state: route_after_plan(state, session), session),
        {"execute_action": "execute_action", "summarize_result": "summarize_result"},
    )
    builder.add_conditional_edges(
        "execute_action",
        edge("execute_action", lambda state: route_after_act(state, session), session),
        {
            "execute_action": "execute_action",
            "run_validation": "run_validation",
            "summarize_result": "summarize_result",
            "finish": END,
        },
    )
    builder.add_conditional_edges(
        "run_validation",
        edge("run_validation", lambda state: route_after_validation(state, session), session),
        {
            "execute_action": "execute_action",
            "review_result": "review_result",
            "summarize_result": "summarize_result",
        },
    )
    builder.add_conditional_edges(
        "review_result",
        edge("review_result", lambda state: route_after_review(state, session), session),
        {"execute_action": "execute_action", "summarize_result": "summarize_result"},
    )
    builder.add_conditional_edges(
        "summarize_result",
        edge("summarize_result", lambda state: route_after_summarize(state, session), session),
        {"execute_action": "execute_action", "finish": END},
    )
    return builder.compile(checkpointer=checkpointer)
