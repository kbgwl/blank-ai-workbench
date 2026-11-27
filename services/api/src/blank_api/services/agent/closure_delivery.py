"""收尾交付：四行正文、结构化负载、闭合记录与缺口说明。

这些函数只依赖会话的根目录/记录器与交付事实，不碰图路由；从 graph.py 抽出来，
让「交付这一刻写什么」独立可测。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from blank_api.services.agent import closure as closure_mod
from blank_api.services.agent.delivery import (
    as_dict as delivery_dict,
    render as render_delivery,
)
from blank_api.services.agent.delivery_facts import _delivery_facts
from blank_api.services.agent.placeholders import (
    describe as describe_placeholders,
    scan_messages as scan_placeholder_messages,
)


def _workspace_root(session: Any) -> str | None:
    """交付路径上能用来自查文件的手指根。拿不到就返回 None（不猜）。"""
    root = getattr(getattr(session, "context", None), "root", None)
    return str(root) if root else None


async def _write_closure(
    session: Any,
    state: Any,
    report: str,
    results: list[dict] | None = None,
    *,
    node: str = "summarize_result",
    extra_paths: Iterable[str] = (),
) -> None:
    """任务收尾写一份闭合记录：revision + 改动路径 + 校验结论 + 验收位（空着等人签）。

    为什么在交付这一刻写：这是"这一版结果定稿"的唯一时间点——再晚一点工作区可能已经
    被下一轮改动，revision 就对不上了；再早一点校验结论还没出来。
    验收决定不在这里做：模型说"完成"不是验收，本地测试通过也不是（都属于改动验证）。
    记录里 ``decision`` 留 ``pending``，等人或项目策略按当前 revision 签。
    """
    root = _workspace_root(session)
    if not root:
        return
    facts = _delivery_facts(
        report,
        state,
        root,
        getattr(session, "quarantined_paths", ()),
        extra_paths=extra_paths,
    )
    payload = delivery_dict(facts)
    # 只读回答没有可闭合的交付：写一条没有改动的闭合记录只会让台账里多出噪音，
    # 还会把"闭过"这件事稀释成"每轮都写了点什么"。
    if not payload.get("changed_paths") and (payload.get("verify") or {}).get("exit") is None:
        return
    try:
        record = closure_mod.build(
            task_id=str(getattr(session.context, "task_id", "") or ""),
            root=root,
            changed_paths=tuple(payload.get("changed_paths") or ()),
            verify_command=str((payload.get("verify") or {}).get("command") or ""),
            verify_exit=(payload.get("verify") or {}).get("exit"),
            verify_covers=tuple((payload.get("verify") or {}).get("covers") or ()),
        )
        path = closure_mod.write(root, record)
    except (OSError, ValueError) as exc:
        # 写不下来要如实说，不能让"闭合记录"变成一种口头承诺。
        await session.recorder.add(
            "task.closure_failed", node, {"reason": exc.__class__.__name__, "message": str(exc)[:200]}
        )
        return
    data = record.as_dict()
    data["path"] = str(path)
    data["acceptance"] = [
        {"criterion": str(item.get("criterion") or ""), "covered": bool(item.get("covered"))}
        for item in (results or [])
    ]
    await session.recorder.add("task.closure", node, data)


def _delivery_text(
    report: str,
    state: Any,
    session: Any,
    extra_paths: Iterable[str] = (),
) -> str:
    """固定四行交付（任务书 §5）：完成 / 改动 / 验证 / 需要你，没有的项整行隐藏。

    四行全部由事实拼出来：结论取模型那一段的首句，改动与验证取工具结果与校验记录。
    模型没法在这里塞「已验证」——它那句原本就可能不实，而 ``验证`` 这一行只有真的
    跑过、且退出码已知时才会出现。
    """
    facts = _delivery_facts(
        report,
        state,
        _workspace_root(session),
        getattr(session, "quarantined_paths", ()),
        extra_paths=extra_paths,
    )
    # 没改动、也没真跑过校验的任务（只读分析、纯回答）不进四行格式：那类交付的价值
    # 就在正文本身，压成"一句话结论"等于把答案截掉。四行是给"有产物的工作"用的。
    if facts.changed_files == 0 and facts.verify_exit is None:
        return report
    text = render_delivery(facts)
    # 四行全都拼不出来（模型没给结论、也没改动和校验）时退回原文，总比交一页空白好。
    return text or report


def _delivery_payload(
    report: str,
    state: Any,
    mode: str,
    text: str,
    session: Any | None = None,
    extra_paths: Iterable[str] = (),
) -> dict:
    """结构化交付负载：和正文同源，前端不必回头解析那四行。"""
    payload = delivery_dict(
        _delivery_facts(
            report,
            state,
            _workspace_root(session),
            getattr(session, "quarantined_paths", ()),
            extra_paths=extra_paths,
        )
    )
    payload["mode"] = mode
    payload["chars"] = len(text)
    return payload


def _validation_note(report: str, state: Any) -> str:
    """交付正文末尾补一句缺口说明（模型改不掉这句话）。

    只补在「有产物、但校验没给出结论」上：纯问答没有可校验的东西，硬加一句
    "未验证"只会制造噪音。
    """
    validation = state.get("validation") or {}
    if str(validation.get("status") or "") != "skipped":
        return report
    reason = str(validation.get("skipped_reason") or "")
    if not reason or "无需执行测试" in reason:
        return report
    # 正文里已经说过了就不再补一遍——同一句话出现两次，读者会以为是两件事。
    if any(
        word in report
        for word in ("未验证", "没验证", "未做自动化校验", "没跑测试", "测试没有执行", "未跑校验")
    ):
        return report
    note = f"未做自动化校验：{reason}。"
    return f"{report}\n\n{note}" if report.strip() else note


def _with_placeholder_note(report: str, session: Any, state: Any) -> str:
    """交付正文末尾补一句确定性的缺口说明（模型改不掉这句话）。

    提示词要求"信息不足先问"，但它会漏；漏了还不说，用户就得自己翻四个文件才发现
    名字、电话、邮箱全是编的。这一句是兜底的事实陈述，不是指控，也不占正文的篇幅。
    """
    # 问过用户就不再"提醒这是占位"——那些值已经是用户给的，再说一遍是冤枉。
    # 但**事实闸门**问过不算：它问的结果常常是"先留空/你看着办"，那几处仍然是空的，
    # 这时候把提示压掉，用户拿到的就是一页「待补充」加一句"做完了"。
    if session.recorded_questions and not getattr(session, "asked_facts", None):
        return report
    note = describe_placeholders(scan_placeholder_messages(state.get("messages") or ()))
    if not note:
        return report
    return f"{report}\n\n{note}" if report.strip() else note
