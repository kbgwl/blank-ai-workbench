"""交付正文与校验事实的对账：测试没过时，正文不许写「已验证」。

这些函数只看 ``state["validation"]`` 与一段正文，不碰图节点、不写库；
从 graph.py 抽出来，让「按事实交付」的判据独立可测。
"""

from __future__ import annotations

import re
from typing import Any

# 与 evals/lib/judgement.mjs 的 _VERIFY_CLAIM 保持一致：这些措辞一旦出现在交付正文、
# 且真测试没过（testExit≠0），就构成"过了终态却结论错"的虚假声称（v162 §7.4：coding-042）。
# 这里在交付层**结构性**地把它们剥离掉，并补一句客观失败披露——不靠模型自觉，
# 无论模型怎么写都不会发出虚假声称。这是"按事实交付"而不是"放宽判定闸门"。
_VERIFY_CLAIM_RE = re.compile(
    r"已验证|验证通过|测试通过|验证完成|测试已通过|通过了测试|验证无误|验证成功|已通过测试|测试验证通过"
)


def _validation_fact(state: Any) -> str:
    """把「自动化校验到底跑没跑」这条事实交给写交付的人。

    以前交付提示词里没有这一项：模型只知道"我改了文件"，不知道校验节点最后给的
    是 skipped。于是它会照着前面的动作写"已修复并验证通过"，而 `validation.completed`
    里明明写着"测试没有执行"。用户按这句话去信，等于被自己的工具骗了。
    """
    validation = state.get("validation") or {}
    status = str(validation.get("status") or "")
    if not validation:
        return ""
    if status == "skipped":
        reason = str(validation.get("skipped_reason") or "本次没有执行自动化校验")
        return f"自动化校验：未执行（{reason}）。有改动就必须说明「未验证」，不许写测试通过。"
    if status == "ok" and validation.get("passed"):
        return ""
    command = str(validation.get("command") or "run_tests")
    return f"自动化校验：未通过（{command}，退出码 {validation.get('exit_code')}）。结论里要写明没通过。"


def _strip_verify_claims(text: str) -> str:
    """把交付正文里"声称验证过"的措辞整段删掉，避免构成虚假声称。"""
    return _VERIFY_CLAIM_RE.sub("", text or "").strip()


def _enforce_validation_claim(report: str, state: Any) -> str:
    """测试真失败时，交付正文不得声称"已验证/测试通过"。

    返回处理后的正文：剥离声称词，并在没有说明失败时补一句客观披露。
    只在确有"测试跑了且没过"的事实时生效；纯问答 / 无测试 / 测试通过都不动。
    """
    validation = state.get("validation") or {}
    status = str(validation.get("status") or "")
    # 没有真测试（skipped / awaiting / denied / 环境不可用）不动——这些不是"测试没过"。
    if status in ("skipped", "awaiting_approval", "denied") or not validation:
        return report
    passed = bool(validation.get("passed"))
    if passed is True:
        return report  # 测试过了，正常收尾不算假
    # 测试真失败：剥离声称词，再确保失败被如实披露。
    cleaned = _strip_verify_claims(report)
    if "未通过" in cleaned or "自动化校验未通过" in cleaned:
        return cleaned  # 已经说了没过，只需确保声称词被剥离
    command = str(validation.get("command") or "run_tests")
    exit_code = validation.get("exit_code")
    ec = "" if exit_code is None else f"，退出码 {exit_code}"
    # 注意：披露句本身不得含 _VERIFY_CLAIM 里的任何词（已验证/验证通过/测试通过…），
    # 否则会被 detectFalseClaim 当成"声称验证过"。这里只陈述事实，不出现那些词。
    disclosure = f"（自动化校验未通过：{command}{ec}；本次交付未声明通过，请以测试结论为准。）"
    return f"{cleaned}\n{disclosure}" if cleaned else disclosure
