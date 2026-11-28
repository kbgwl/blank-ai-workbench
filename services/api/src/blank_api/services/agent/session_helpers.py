"""AgentSession 的纯辅助：角色映射、工具视图、用量计数。

这些函数不依赖会话状态或图节点；从 graph.py 抽出来，为 AgentSession 外移
减少耦合。
"""

from __future__ import annotations

from blank_api.services.agent.router import LIGHT
from blank_api.services.tools.registry import PROFILE_FULL, PROFILE_LEAN


def tool_profile(tier: str, *, daily: bool = False) -> str:
    """模型档位 → 工具表视图。

    只有轻量档收窄，标准和重型都保持全量。反过来的诱惑是"重型给更多"，但那些
    工具本来就在按需加载里（full 已经是最全的一份），再"多给"只能是把 deferred
    也全下发——那等于把 schema 成本和选择难度一起抬上去，正好和精简的目的相反。

    ``daily``：日常场景默认用 lean 视图。日常任务以读写文件、跑命令为主，
    工具台账/子代理/浏览器/计划模式这些入口用不到，少发一份 schema 就少一截
    固定成本；需要时仍可用 tool_search 拉回。该分支只在 tiered_tools 开启时生效。

    tier 为空表示这一步没有路由（开关关着，或池子里只有一个候选）。此时必须
    返回 full：beta 开关的效果只能是"关掉就完全不变"。
    """
    if daily:
        return PROFILE_LEAN
    return PROFILE_LEAN if tier == LIGHT else PROFILE_FULL


def filter_specs_by_turn_state(specs, turn_state: dict) -> list:
    """按 turn_state 里的命令/Skill 工具约束过滤工具表。

    ``skill_allowed_tools`` 非空时只保留交集；``skill_disallowed_tools`` 再减去。
    ``*`` 出现在禁止项里按"全部禁用"处理（对齐子代理 _child_allowed_tools 语义）。
    没有约束时原样返回，不做任何拷贝以外的操作。
    """
    allowed = set(turn_state.get("skill_allowed_tools") or ())
    disallowed = set(turn_state.get("skill_disallowed_tools") or ())
    if not allowed and not disallowed:
        return specs
    if "*" in disallowed:
        return []
    result = []
    for spec in specs:
        name = getattr(spec, "name", "")
        if allowed and name not in allowed:
            continue
        if name in disallowed:
            continue
        result.append(spec)
    return result


def role_for_node(node: str) -> str:
    return {
        "create_plan": "planner",
        "execute_action": "coder",
        "review_result": "reviewer",
        "summarize_result": "reviewer",
    }.get(node, "coder")


def _tokens_spent(usage: dict) -> int:
    """这个任务到目前为止花掉的 token。

    缓存命中的部分也算在内。它单价低，但仍然是「多跑一步」的代价来源：
    一次调用把 100k 上下文重发一遍，命中率再高也是 100k 的量。
    看绝对量而不再折算折扣价，是因为这里要管的是「别再跑了」，不是结账。
    """
    return int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)


# 会派出子代理、因此把 token 花在"别的线程"上的工具。
# send_message 续的是同一条子代理线程，花的也是主线程预算外的钱，同样要记账。
DELEGATE_TOOLS = frozenset({"spawn_agent", "spawn_agents", "send_message"})


def _delegated_usage(tool: str, data: dict) -> dict:
    """这次工具调用派给子代理的那部分用量（没有就返回空）。

    只有 `spawn_agent` / `spawn_agents` 的 data 里带 usage，其余工具返回空 dict：
    主线程整轮还多，而它一行都不写在主线程的 `usage` 里。原来两道预算只看 `usage`，
    于是"派出去多少"在预算上是隐形的——token 预算能一路不报警地把钱花在别人的窗口里。
    """
    if tool not in DELEGATE_TOOLS or not isinstance(data, dict):
        return {}
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return {}
    return {key: value for key, value in usage.items() if key != "latency_ms"}
