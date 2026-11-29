"""节点入口的跳转事件与审批判定入口：两者都只读会话。"""

from __future__ import annotations

from typing import Any

from blank_api.services.tools.base import ToolDefinition


def _decision(session: Any, tool: ToolDefinition, arguments: dict):
    """审批门与网关共用同一个判定入口，两边口径不可能漂移。"""
    return session.gateway.decide(tool, arguments, session.context)


async def emit_transition(session: Any, node: str) -> None:
    """节点入口：把"为什么进到我这里"落成一条事件。

    目标对不上就丢掉，不记：图会重算边，留一条 ``to`` 不是自己的解释只会让时间线
    自相矛盾——宁可少一行，也不要一行错的。
    """
    pending = getattr(session, "pending_transition", None) or {}
    if not pending:
        return
    session.pending_transition = {}
    if pending.get("to") != node:
        return
    await session.recorder.add("agent.transition", node, pending)
