"""只读工具的推测执行：提前跑、执行点取回、失败静默退化。

这些函数只依赖会话的 gateway/hooks/speculative 槽位；从 graph.py 抽出来，
为 AgentSession 外移减少耦合。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace as dc_replace
from typing import Any

from blank_api.services.features import is_enabled as feature_enabled
from blank_api.services.tools.base import ToolOutcome, validate_arguments

# 只有这些只读工具值得提前跑；写工具提前执行会越过审批。
_SPECULATIVE_TOOLS = frozenset({"read_file", "glob", "search_code"})


def _speculation_key(name: str, arguments: dict) -> str:
    payload = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
    return f"{name}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


class _DeferredReads:
    """推测执行期间先把「读过哪个文件」攒着，不直接落到会话状态里。

    read_file 会把 (size, mtime, sha) 记进 file_state，写工具靠它判断「读过没有」。
    如果这次推测最后被驳回、被钩子拦下、或被空转断路器拦住，那条记录不能让模型
    凭空获得「看过文件」的资格——否则读后写闸门会被一次没交付的预读绕开。
    真正交付时再在 _dispatch 里补记。
    """

    def __init__(self) -> None:
        self.reads: list[dict] = []

    def record_read(
        self,
        relative: str,
        *,
        size: int,
        mtime_ns: int,
        sha256: str = "",
        lines: int = 0,
        summary: str = "",
    ) -> None:
        self.reads.append(
            {
                "relative": str(relative),
                "size": int(size),
                "mtime_ns": int(mtime_ns),
                "sha256": str(sha256 or ""),
                "lines": int(lines or 0),
                "summary": str(summary or ""),
            }
        )

    def record_write(self, root, relative: str) -> None:  # 只读工具不会写
        return None

    def forget(self, relative: str) -> None:
        return None

    def guard(self, relative: str) -> dict:
        return {
            "path": str(relative),
            "was_read": False,
            "size": None,
            "mtime_ns": None,
            "sha256": "",
        }


async def _speculative_read(
    session: Any, tool, arguments: dict
) -> tuple[ToolOutcome, list[dict]] | None:
    """提前把只读工具跑掉。失败不抛出：丢了缓存，真实执行会按原路给出准确结果。"""
    context = session.context
    deferred = _DeferredReads() if getattr(context, "file_state", None) is not None else None
    if deferred is not None:
        context = dc_replace(context, file_state=deferred)
    try:
        outcome = await asyncio.wait_for(
            tool.handler(context, dict(arguments)), timeout=tool.timeout_seconds + 5
        )
    except Exception:  # noqa: BLE001 - 推测失败只是少了一次提前量，不能影响任务
        return None
    return outcome, (deferred.reads if deferred is not None else [])


async def _start_speculation(session: Any, call: dict) -> None:
    """流式参数刚落定时调用：只调度后台任务，绝不等待执行完。"""
    if not feature_enabled("speculative_tools"):
        return
    # 只在一档完全访问模式做：那里不会弹审批，提前执行不会越过任何人的决定。
    if str(getattr(session, "permission_mode", "") or "") != "bypass":
        return
    name = str(call.get("name") or "")
    arguments = call.get("arguments")
    if name not in _SPECULATIVE_TOOLS or not isinstance(arguments, dict):
        return
    # pre_tool_use 钩子可能拒绝或改写这次调用；在它裁决之前执行，会破坏
    # 「被拦下的工具一定没跑过」这条契约。有钩子就放弃提前量，走正常链路。
    hook_specs = (getattr(session.hooks, "hooks", {}) or {}).get("pre_tool_use") or ()
    if any(getattr(spec, "applies", lambda _target: True)(name) for spec in hook_specs):
        return
    getter = getattr(session.gateway, "get", None)
    tool = getter(name) if callable(getter) else None
    if tool is None or validate_arguments(tool.input_schema, arguments) is not None:
        return
    # 测试里常用 object.__new__ 的轻量会话，只给 _call_adapter 需要的属性；
    # 没有推测槽位就退化为不推测，不能反过来让模型调用失败。
    slots = getattr(session, "speculative", None)
    if not isinstance(slots, dict):
        return
    key = _speculation_key(name, arguments)
    if key in slots:
        return
    slots[key] = asyncio.create_task(_speculative_read(session, tool, arguments))


async def _take_speculation(
    session: Any, item: Any
) -> tuple[ToolOutcome, list[dict]] | None:
    """执行点取回提前量；没有、跑失败或形状不对都返回 None（走正常执行）。"""
    slots = getattr(session, "speculative", None)
    if not isinstance(slots, dict):
        return None
    task = slots.pop(_speculation_key(item.name, item.arguments), None)
    if task is None:
        return None
    try:
        result = await task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        return None
    if (
        not isinstance(result, tuple)
        or len(result) != 2
        or not isinstance(result[0], ToolOutcome)
    ):
        return None
    return result[0], list(result[1] or ())


def _clear_speculation(session: Any) -> None:
    slots = getattr(session, "speculative", None)
    if not isinstance(slots, dict):
        return
    for task in slots.values():
        if not task.done():
            task.cancel()
    slots.clear()
