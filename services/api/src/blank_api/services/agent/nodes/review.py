"""审查节点：交付前的独立审查与验收条件对账。

从 graph.py 抽出；图通过 nodes.review 导入。
"""

from __future__ import annotations

import json

from blank_api.services.agent.closure_delivery import _workspace_root
from blank_api.services.agent.gates import MAX_REPAIR_ROUNDS
from blank_api.services.agent.parsing import _extract_json
from blank_api.services.agent.placeholders import scan_messages as scan_placeholder_messages
from blank_api.services.agent.review import _review_done_when, _review_scope_detail
from blank_api.services.agent.session import AgentSession
from blank_api.services.agent.state import AgentState
from blank_api.services.agent.transitions import emit_transition
from blank_api.services.agent.usage import merge_usage
from blank_api.services.models.base import ModelError


async def review_result_node(state: AgentState, session: AgentSession) -> AgentState:
    """Review the produced change and validation evidence before delivery."""
    node = "review_result"
    await session.recorder.add("node.started", node, {})
    await emit_transition(session, node)
    scope_text, scope_paths, scope_facts = _review_scope_detail(
        state,
        _workspace_root(session),
        str(state.get("base_sha") or ""),
    )
    criteria = [
        str(item).strip()
        for item in ((state.get("goal_spec") or {}).get("done_when") or [])
        if str(item).strip()
    ]
    criteria_text = ""
    if criteria:
        listed = "\n".join(f"{index}. {text}" for index, text in enumerate(criteria, start=1))
        criteria_text = (
            "\n\n验收条件（done_when，这是本轮交付判据，逐条判定）：\n"
            f"{listed}\n"
            "输出 JSON 必须额外带 done_when 数组，与上面条件一一对应："
            '[{"text": "原条件", "status": "met|unmet|unverifiable", '
            '"evidence": "工具结果/文件路径/命令输出"}]\n'
            "只有 status=met 且 evidence 非空才算证明过；缺条目、缺证据、unmet、"
            "unverifiable 都视为未证明，approved 必须为 false。"
        )
    prompt = (
        "你是交付审查 Agent。请审查当前任务的工具结果、测试结论和验收条件，"
        "只输出 JSON：{\"approved\": true, \"findings\": [\"...\"], \"summary\": \"...\"}。"
        "如果发现实现缺陷、测试不足或验收条件未覆盖，approved 必须为 false，并给出可执行修复意见。\n\n"
        f"{scope_text}\n\n"
        "确定性范围里的 sha 与四组路径来自 git 本身，是硬事实：结论不能与它矛盾"
        "（例如清单里有改动却说没有改动；或对清单外的文件提出阻塞意见）。\n\n"
        "审查时以这份清单为准：只评清单里的文件，不要对没改过的文件提意见。"
        "清单为空时，检查重点放在「结论是否与工具结果一致」上，而不是找代码问题。\n\n"
        "交付底线（命中任何一条都判 approved=false，并指出文件与修法）：\n"
        "1. 前端像通用 AI 仪表盘：大面积渐变、每块圆角+阴影、KPI 卡片墙、emoji 图标、"
        "满屏胶囊按钮；或数值没有单位、关键数字可能显示 undefined。\n"
        "2. 前端改动没有在最新代码上跑过 browser_check，或检查里还有控制台错误、"
        "失败请求、未通过的动作。只断言元素存在不算验过，要看打开时有什么、点一下变没变。\n"
        "3. 安全问题：静态文件可路径穿越、请求体无上限、输入无类型/长度校验、"
        "对外 URL 不是 http(s)、密钥明文落盘或回传、静态页缺 CSP/nosniff/frame-ancestors、"
        "服务默认绑到 0.0.0.0。\n"
        "4. 代码规范：命名/注释/错误处理与周边不一致；留 TODO、空方法体、假数据冒充完成；"
        "为将来预留的抽象或未被要求的依赖。\n"
        "5. 交付结论与工具事实不一致：测试失败说通过、没跑检查说验过、未完成说完成。\n"
        "6. 文档、PPT 或页面像 AI 模板：空泛开场、背景-意义-目标-挑战-方案-展望套模板、"
        "满篇 bullet、三栏图标、emoji、无数据支撑的宏大结论，或出现「赋能/抓手/闭环/"
        "生态/显著提升」这类套话；或用无关图片/编造截图凑版面、留「此处配图」占位。"
        f"{criteria_text}"
    )
    try:
        result = await session.ask(state, prompt, node)
        parsed = _extract_json(result["text"])
        review = {
            "approved": bool(parsed.get("approved")),
            "findings": [str(item) for item in (parsed.get("findings") or [])][:12],
            "summary": str(parsed.get("summary") or ""),
        }
        # done_when 是交付判据，不能只问一句「验收条件覆盖了吗」就算过：逐条对账，
        # 任何一条没有明确证据都判死。机器判据在验证节点已经跑过；这里补的是人话判据。
        done_rows, unproven = _review_done_when(criteria, parsed.get("done_when"))
        if criteria:
            review["done_when"] = done_rows
        if unproven:
            review["approved"] = False
            review["findings"] = [
                f"验收条件未证明：{text}" for text in unproven[:6]
            ] + review["findings"]
            review["findings"] = review["findings"][:12]
        rounds = int(state.get("review_rounds") or 0) + 1
        # 修复预算必须与验证回路共用同一个计数器：两个独立计数器会把"最多 3 轮自动修复"
        # 实际放大到 6~8 轮，既费钱也违背验收口径。
        total_repairs = int(state.get("repair_rounds") or 0) + (0 if review["approved"] else 1)
        # 占位审计：模型没问就自己编，是这一行最常见的"假完成"。只在**没问过用户**时算——
        # 问过之后那些值就是用户给的，再报"这是占位"是冤枉它。
        # 不据此把 approved 打回 false：占位不等于实现缺陷，模板类任务本来就要占位；
        # 该做的是让它**显形**（依据条可见 + 交付正文里说一句），而不是烧一轮修复预算。
        hits = [] if session.recorded_questions else scan_placeholder_messages(state.get("messages") or ())
        if hits:
            review["placeholder_hits"] = hits
            tokens = "、".join(dict.fromkeys(str(item["token"]) for item in hits))[:120]
            review["findings"] = [
                f"用了占位值（{tokens}）：这些信息只有用户能提供，应当先问再写",
                *review["findings"],
            ][:12]
        await session.recorder.add(
            "review.completed",
            node,
            {
                **review,
                "round": rounds,
                "repair_rounds": total_repairs,
                # 审查范围进事件：事后能回答"这次到底审了什么"，
                # 而不是只有一句 approved。
                "scope": scope_paths,
                **({"scope_facts": scope_facts} if scope_facts else {}),
            },
        )
        return {
            "messages": result["messages"],
            "review": review,
            "review_rounds": rounds,
            "repair_rounds": total_repairs,
            "usage": merge_usage(state.get("usage") or {}, result["usage"]),
            "status": (
                "failed" if not review["approved"] and total_repairs > MAX_REPAIR_ROUNDS else "running"
            ),
        }
    except (ModelError, ValueError, json.JSONDecodeError) as exc:
        # 审查没结论 ≠ 审查不通过。以前这里返回 approved=False，路由看到
        # "未通过且修复预算还有"就回到 execute_action；而 execute 那边也没什么可改的，
        # 于是 审查→执行→审查 空转到预算耗尽。实测一个只有 6 次工具调用的任务，
        # 被这条回路放大成 31 次执行 + 27 次审查、35 万 token，产出还是原样。
        #
        # 正确做法：审查失败当作"这次没有审查结论"，直接放行并在交付里写明没审成。
        #
        # 例外：有 done_when 时不能放行。判据一条都没被核对过，却按"没审成"交付，
        # 等于用一个解析失败换一次伪成功——这正是质量底线要堵的形态。
        if criteria:
            rounds = int(state.get("review_rounds") or 0) + 1
            total_repairs = int(state.get("repair_rounds") or 0) + 1
            review = {
                "approved": False,
                "unavailable": True,
                "findings": ["独立审查未完成，done_when 未核对，不能判通过"],
                "summary": "",
                "done_when": [
                    {"text": text, "status": "missing", "evidence": ""} for text in criteria
                ],
            }
            await session.recorder.add(
                "review.unavailable",
                node,
                {"reason": str(exc)[:300], "looped": True, "done_when": True},
            )
            await session.recorder.add(
                "review.completed",
                node,
                {
                    **review,
                    "round": rounds,
                    "repair_rounds": total_repairs,
                    "scope": scope_paths,
                    **({"scope_facts": scope_facts} if scope_facts else {}),
                },
            )
            return {
                "review": review,
                "review_rounds": rounds,
                "repair_rounds": total_repairs,
                "status": "failed" if total_repairs > MAX_REPAIR_ROUNDS else "running",
            }
        await session.recorder.add(
            "review.unavailable", node, {"reason": str(exc)[:300], "looped": False}
        )
        return {
            "review": {
                "approved": True,
                "unavailable": True,
                "findings": ["独立审查未完成：审查模型未返回可解析结论"],
                "summary": "",
            },
            "review_rounds": int(state.get("review_rounds") or 0) + 1,
            "status": "running",
        }
