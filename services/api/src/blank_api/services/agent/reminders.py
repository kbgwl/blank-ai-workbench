"""对话侧提醒与工具调用形状：计划模式、待办催办、工具名/参数读取。

这些函数只读消息与会话的提醒计数，不改图状态；从 graph.py 抽出来，
让「这一轮该提醒什么」独立可测。
"""

from __future__ import annotations

import json
from typing import Any

from blank_api.services import plan_mode
from blank_api.services.permissions import MODE_PLAN

# 待办提醒的两个阈值（对标 Claude 的 `h8e = {TURNS_SINCE_WRITE:10,
# TURNS_BETWEEN_REMINDERS:10}`）：连续 10 轮没更新待办才提，提过一次之后
# 再空转 10 轮才会提第二次。两道闸缺一不可——只留第一道，模型偶尔回一句
# "还在做"就又沉默十轮；只留第二道，第一轮就会先被催一次。
TODO_TURNS_SINCE_WRITE = 10
TODO_TURNS_BETWEEN_REMINDERS = 10


def tool_call_name(call: dict) -> str:
    return str((call.get("function") or {}).get("name") or call.get("name") or "")


def tool_call_args(call: dict) -> dict:
    raw = (call.get("function") or {}).get("arguments")
    if raw in (None, ""):
        raw = call.get("args")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _turns_since_tool(messages: list[dict], names: tuple[str, ...]) -> int:
    """从末尾往回数：最后一次调用 ``names`` 之后过了几个助手回合。

    只数助手消息，不数工具回执与附件：一个回合里可能有五六条工具结果，
    按消息条数算会把"刚更新过待办"的数成"已经过了很久"。
    """
    count = 0
    for item in reversed(messages or []):
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        calls = item.get("tool_calls") or []
        if any(tool_call_name(call) in names for call in calls if isinstance(call, dict)):
            return count
        count += 1
    return count


def turn_reminders(session: Any, messages: list[dict]) -> list[str]:
    """本轮要追加的对话侧提醒（对标 Claude 的 attachment 组装）。

    三条来源，全部**追加在末尾**、不写回 state：

    1. 计划模式：第一轮与之后每 5 轮给完整版（阶段 1-5 + 收尾铁律），其余给一行
       精简版。计划模式的约束必须**每轮**都在场——只靠系统提示写一次，模型几轮
       之后就会开始"顺手改一下"。
    2. 刚退出计划模式：给一条"可以动手了 + 先把计划落成待办"的提醒。少了这条，
       模型经常继续按只读那套自我约束，白白多绕一轮。
    3. 待办久未更新：催一次。提醒里带上当前清单，模型不用回翻历史。
    """
    root = session.context.root
    task_id = session.context.task_id
    policy = getattr(session.context, "permissions", None)
    relpath = str(getattr(policy, "plan_file", "") or "") or plan_mode.plan_relpath(task_id)
    turn_state = getattr(session.context, "turn_state", {}) or {}
    out: list[str] = []

    if session.permission_mode == MODE_PLAN:
        session.plan_reminder_turns += 1
        exists = plan_mode.plan_exists(root, task_id)
        if turn_state.pop("plan_reentry", False):
            out.append(plan_mode.reentry_reminder(relpath))
        if plan_mode.reminder_is_full(session.plan_reminder_turns):
            out.append(plan_mode.full_reminder(relpath, exists))
        else:
            out.append(plan_mode.sparse_reminder(relpath))
        # 计划阶段不催待办：那时候该产出的是计划，不是勾选进度。
        return out

    session.plan_reminder_turns = 0
    exited = turn_state.pop("plan_exited", "")
    if exited:
        exists = plan_mode.plan_exists(root, task_id)
        out.append(plan_mode.exit_reminder(str(exited), exists))

    idle = _turns_since_tool(messages, ("update_plan",))
    if idle >= TODO_TURNS_SINCE_WRITE and idle - session.todo_nagged_at >= TODO_TURNS_BETWEEN_REMINDERS:
        steps = (getattr(session.context, "plan_state", {}) or {}).get("steps") or []
        out.append(plan_mode.todo_nag(list(steps)))
        session.todo_nagged_at = idle
    return out
