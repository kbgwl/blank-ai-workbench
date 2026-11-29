"""运行中插话与守护审阅：从事件流读事实，不改图状态。

这些函数只依赖会话的 recorder/session_factory 与事件表；从 graph.py 抽出来，
为 AgentSession 外移减少耦合。
"""

from __future__ import annotations

import time
from typing import Any

from blank_api.services.agent.notifications import authored
from blank_api.services.hooks import EXPAND_PAYLOAD_KEYS, run_expansion_hooks


async def drain_steer(session: Any, node: str, step: int = 0) -> list[dict]:
    """取出用户在运行中插入的指令，转成一条 user 消息。

    队列放在事件日志里而不是内存里：桌面壳重启、多次审批恢复之后，
    用户排的这句话都还在，不会因为进程换了就丢。

    插话里的斜杠命令与提交路径走同一套展开钩子：入队时把上游那五个键随行带进来，
    抽干时跑 ``user_prompt_expansion``，钩子否决就这条不注入。两处共用
    :func:`run_expansion_hooks`，载荷与处置不分叉。
    """
    from sqlalchemy import select

    from blank_api.models.task import AgentEvent

    try:
        async with session.session_factory() as db:
            if session.steer_cursor <= 0:
                # 恢复运行时 AgentSession 是新建的，游标会回到 0；如果不先对齐到
                # 最后一条 steer.applied，审批恢复后所有历史插话会被重复注入。
                applied = (
                    await db.execute(
                        select(AgentEvent.seq)
                        .where(
                            AgentEvent.task_id == session.context.task_id,
                            AgentEvent.type == "steer.applied",
                        )
                        .order_by(AgentEvent.seq.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                session.steer_cursor = int(applied or 0)
            rows = (
                (
                    await db.execute(
                        select(AgentEvent)
                        .where(
                            AgentEvent.task_id == session.context.task_id,
                            AgentEvent.type == "steer.queued",
                            AgentEvent.seq > session.steer_cursor,
                        )
                        .order_by(AgentEvent.seq)
                    )
                )
                .scalars()
                .all()
            )
    except Exception:  # 插话是增强能力，读失败就当没有，不要让任务挂掉
        return []

    texts: list[str] = []
    for row in rows or []:
        payload = row.payload or {}
        # 斜杠命令的插话：界面显示原话，模型读展开后的正文。
        message = str(payload.get("expanded") or payload.get("message") or "").strip()
        if not message:
            continue
        # 展开载荷是入队时随行带进来的五个键；没有这五个键 = 这句不是斜杠命令展开来的，
        # 一个钩子都不跑（与"没配钩子"同形）。
        expansion = {key: payload[key] for key in EXPAND_PAYLOAD_KEYS if payload.get(key)}
        outcome = await run_expansion_hooks(
            session.hooks, session.recorder, expansion or None, node=node
        )
        if outcome.blocked:
            # 钩子否决的是"这次展开"：展开后的正文不进上下文（用户原话与否决理由都留在
            # 事件时间线里）。游标照样推进，否则这条会被一遍遍重新读出来。
            session.steer_cursor = max(session.steer_cursor, int(row.seq))
            continue
        if outcome.notes:
            # 钩子补的上下文跟着这句一起进模型，别只在审计里留个"注入了几段"。
            message = f"{message}\n\n" + "\n".join(f"- {note}" for note in outcome.notes)
        texts.append(message)
        session.steer_cursor = max(session.steer_cursor, int(row.seq))
        queued_at = payload.get("queued_at")
        delay_ms = 0
        if isinstance(queued_at, (int, float)) and queued_at > 0:
            delay_ms = max(0, int(time.time() * 1000 - queued_at))
        session.steer_metrics["count"] = int(session.steer_metrics.get("count") or 0) + 1
        session.steer_metrics.setdefault("steps", []).append(
            {"step": step, "chars": len(message), "delay_ms": delay_ms}
        )
        await session.recorder.add(
            "steer.applied",
            node,
            {"step": step, "chars": len(message), "delay_ms": delay_ms},
        )

    if not texts:
        return []
    joined = "\n".join(f"- {item}" for item in texts)
    return [
        authored(
            {
                "role": "user",
                "content": (
                    "用户在你运行期间补充了以下指示，请从下一步开始遵守，已经完成的操作不要重做：\n"
                    f"{joined}"
                ),
            },
            session.run_id,
        )
    ]


def guardian_review_of(seq: int, run_id: str, payload: dict) -> dict:
    """一条 `guardian.reviewed` 事件 → 审阅轨迹里的判定条目（投影，不是第二本账）。

    刻意**不带 arguments**：参数里可能有主机路径与密钥，而 `approval_key` 这枚指纹足够把它
    对回审批卡与工具调用行。老事件没有 `outcome` 就不写这个键——缺键是"当时没记"，
    补成空串会被读成"记过了、没有去向"。
    """
    review = {
        "seq": int(seq),
        "run": str(run_id or ""),
        "tool": str(payload.get("tool") or ""),
        "approval_key": str(payload.get("approval_key") or ""),
        "verdict": str(payload.get("verdict") or ""),
        "reasons": list(payload.get("reasons") or []),
        "model": str(payload.get("model") or ""),
        "latency_ms": int(payload.get("latency_ms") or 0),
    }
    if "outcome" in payload:
        review["outcome"] = str(payload["outcome"])
    return review


async def guardian_reviews_for(session: Any) -> list[dict]:
    """这次压缩之前，本任务审过哪几次——真源只有事件流，不碰会话内存。

    为什么不能拿 `AgentSession` 上的副本：驳回或暂停之后再跑一次，会话是**新建**的
    （和 `drain_steer` 同一个理由），上一轮的审查仍是这条任务的事实。真链路实测过这个形状：
    4 次审查之后又压缩了 6 窗，内存副本一条都带不过来，`reviews` 全是空的。
    """
    from sqlalchemy import select

    from blank_api.models.task import AgentEvent

    async with session.session_factory() as db:
        rows = (
            await db.execute(
                select(AgentEvent.seq, AgentEvent.run_id, AgentEvent.payload)
                .where(
                    AgentEvent.task_id == session.context.task_id,
                    AgentEvent.type == "guardian.reviewed",
                )
                .order_by(AgentEvent.seq)
            )
        ).fetchall()
    return [
        guardian_review_of(
            int(row.seq),
            str(row.run_id or ""),
            row.payload if isinstance(row.payload, dict) else {},
        )
        for row in rows
    ]
