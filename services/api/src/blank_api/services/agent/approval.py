"""审批身份与有效期：纯函数，不依赖图或会话。"""

from __future__ import annotations

import hashlib
import os

from blank_api.services.tools.base import approval_key


def approval_resource_path(name: str, arguments: dict) -> str:
    """从工具参数里提取这次操作针对的资源路径（v0.10.1 §3.2）。

    审批事件的完整身份里要有"动的是哪个东西"：审计里只写 `run_shell` 不写命令、
    只写 `read_file` 不写路径，出了争议就没法对质。取常见键的第一个非空值，
    命令类工具回退到 command 首行；都不满足就空串，不编造。
    """
    for key in ("path", "file", "file_path", "target", "dir", "directory", "url"):
        value = str(arguments.get(key) or "").strip()
        if value:
            return value
    command = str(arguments.get("command") or "").strip()
    return command.splitlines()[0][:200] if command else ""


def approval_identity(
    task_id: str, call_key: str, tool: str, arguments: dict
) -> dict[str, str]:
    """一次待审批调用的稳定身份（v0.10.1 §3.2）。

    唯一匹配条件是 approval_id + tool_call_id + tool_name + arguments_hash——
    不能只按文件名、工具名或 task_id 判定授权（Clipboard_Screenshot 教训）。
    approval_id 从 task + 模型调用 id + 参数哈希派生：同一张卡在图重放/审批恢复
    时算出同一个 id（幂等判定的依据），不同的调用永不撞号。
    """
    args_hash = approval_key(tool, arguments)
    raw = f"{task_id}|{call_key}|{tool}|{args_hash}"
    approval_id = "apr-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return {
        "approval_id": approval_id,
        "tool_call_id": call_key,
        "tool": tool,
        # 任务单 §3.2 用的字段名是 tool_name；历史代码一路用 tool。两个都给，
        # 不改旧消费点，也不让「按四元匹配」少一元（tool_name 进得了校验侧）。
        "tool_name": tool,
        "arguments_hash": args_hash,
        "resource_path": approval_resource_path(tool, arguments),
    }


def approval_ttl_seconds() -> int:
    """审批卡的有效期。默认 24 小时，夹在 60 秒 ~ 24 小时之间。

    原先是写死的 5 分钟，后来放宽到 30 分钟。真实失败历史里仍有 14/26 条是
    「审批卡过期，任务直接死」——人离开工位吃个饭、开个会回来，活已经没了。
    审批卡不是定时炸弹：用户明确点过「完全访问」之后，高风险动作本来就少，
    让它在一天内保持可批，比逼着人守在屏幕前更符合“自主完成”的承诺。
    需要更严的部署可以用 ``BLANK_APPROVAL_TTL_SECONDS`` 调短（最小 60 秒）；
    超过 24 小时不再放宽，避免一张卡挂到上下文和代码都过期。
    """
    raw = os.environ.get("BLANK_APPROVAL_TTL_SECONDS", "").strip()
    try:
        value = int(raw) if raw else 24 * 3600
    except ValueError:
        value = 24 * 3600
    return max(60, min(value, 24 * 3600))
