"""对话历史的轻量操作：插图、交接笔记、fork 剪裁、取最后一句用户输入。

这些函数只吃消息列表/图状态，不依赖节点或运行时；从 graph.py 抽出来，
让「历史怎么摆」独立可测。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from blank_api.services.agent.notifications import authored
from blank_api.services.models.base import ChatMessage


def attach_vision_images(chat: list[ChatMessage], images: Sequence[dict] | None) -> None:
    """把本轮图片挂到最后一条用户消息上。

    图片本身不进 state（检查点会把它序列化进数据库，20MB 的截图能把一轮任务
    撑爆），只挂在这一次请求的 chat 上；历史里留一句文字说明即可。
    这一趟请求用的临时对象，请求发完就没了。
    """
    if not images:
        return
    for message in reversed(chat):
        if message.role == "user":
            message.images = list(images)
            return


def _insert_handoff(messages: list[dict], block: str, *, run_id: str = "") -> list[dict]:
    """交接笔记放在尾部，而不是系统提示之后。

    提示词缓存按"最长的相同前缀"计价，往中间插一条新消息会让它之后的全部内容失效，
    等于每次压缩都把整段历史重新算一遍。放到尾部只改动结尾，前缀仍然可复用。

    位置选在最后一条 user 指令之前：指令保持最后一条，模型才会把它当"这次要做的事"。
    """
    if not block:
        return list(messages)
    entry = authored({"role": "system", "content": block}, run_id)
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return [*messages[:index], entry, *messages[index:]]
    return [*messages, entry]


def _fork_history(messages: list[dict]) -> list[dict]:
    """fork 能继承的对话：去掉还没拿到回执的那一次工具交换。

    节点开始时 state 里的最后一条是模型刚发出的 assistant(tool_calls)，它的
    回执要等这一批工具跑完才写回去。把这种半截交换交给分身，消息序列会变成
    「assistant(tool_calls) 后面直接跟 user」——多数供应商直接 400。剪掉它，
    分身就从最后一条完整消息（通常是用户的提问）之后接着做。
    """
    trimmed = list(messages)
    if trimmed:
        last = trimmed[-1]
        if str(last.get("role") or "") == "assistant" and last.get("tool_calls"):
            trimmed.pop()
    return trimmed


def _last_user_text(state: Any) -> str:
    """取最后一条用户消息。多轮追问时按"最新这句"判意图，而不是原始任务目标。"""
    for item in reversed(state.get("messages") or []):
        if item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            text = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") in (None, "text")
            ).strip()
            if text:
                return text
    return ""


def _effort_keyword_text(messages: list[dict]) -> str:
    """取本轮用户输入里供关键词扫描的文本（ultrathink / ultracode）。

    只扫真实的用户消息：工具回执也是 user 角色但带 ``tool_call_id``，
    不是人的输入，扫到它没有意义。多条用户消息（追问、插话）一起拼上。
    """
    parts: list[str] = []
    for item in messages:
        if item.get("role") != "user" or item.get("tool_call_id"):
            continue
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            parts.append(content)
    return "\n".join(parts)
