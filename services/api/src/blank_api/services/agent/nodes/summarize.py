"""收尾节点主体：交付文本、验收对账、清场与快照差异。

从 graph.py 抽出；图通过 nodes.summarize 导入。``summarize_result_node``
本身（Stop 钩子入口）仍留在 graph.py。
"""

from __future__ import annotations

import asyncio
import json
import re

from blank_api.services.agent.claims import _enforce_validation_claim, _validation_fact
from blank_api.services.agent.closure_delivery import (
    _delivery_payload,
    _delivery_text,
    _validation_note,
    _with_placeholder_note,
    _workspace_root,
    _write_closure,
)
from blank_api.services.agent.git_scope import _in_scratchpad
from blank_api.services.agent.intent import (
    ADVISE_INSTRUCTION,
    REPORT_INSTRUCTION,
    as_report,
    normalize_answer,
)
from blank_api.services.agent.nodes.execute import _collect_hook_context
from blank_api.services.agent.notifications import (
    _subagent_settle_note,
    _with_subagent_note,
    render_subagent_settlement,
)
from blank_api.services.agent.parsing import (
    _extract_json,
    _first_answer_text,
    _last_assistant_text,
)
from blank_api.services.agent.session import AgentSession
from blank_api.services.agent.state import AgentState
from blank_api.services.agent.transitions import emit_transition
from blank_api.services.agent.usage import merge_usage
from blank_api.services.hooks import STOP_HOOK_BLOCK_CAP, stop_hook_block_cap
from blank_api.services.models.base import ModelError


async def _settle_background_subagents(session: AgentSession) -> dict:
    """任务收尾前给后台子代理一个有界等待窗口，并把结果写进事件流。"""
    runner = getattr(getattr(session, "context", None), "subagent_runner", None)
    if runner is None or not hasattr(runner, "settle_background"):
        return {"waited_seconds": 0.0, "finished": [], "cancelled": []}
    outcome = await runner.settle_background()
    if outcome.get("finished") or outcome.get("cancelled"):
        await session.recorder.add(
            "subagent.settled",
            "summarize_result",
            {
                "waited_seconds": outcome.get("waited_seconds", 0),
                "finished": [item.get("agent_id") for item in outcome["finished"]],
                "cancelled": [item.get("agent_id") for item in outcome["cancelled"]],
            },
        )
    return outcome


def _enforce_no_false_claim(report: str, state: AgentState) -> str:
    """交付正文不许说没发生的事：测试没通过、或动作压根没执行。

    两半，都只认事实、不做语义猜测：
    ① 测试真失败时，不得声称"已验证/测试通过"（返回处理后的正文：剥离声称词，
       并在没有说明失败时补一句客观披露）；
    ② 这一轮**没有任何成功的写盘或命令执行**，却写着"已删除/已修改/已执行"——
       在正文最前面钉一句客观事实。真机 3622e0e7：动作被审查拒了，界面照抄
       模型那句"已处理"，人看到的和发生的不是一件事。
    """
    return _enforce_action_claim(_enforce_validation_claim(report, state), state)


# 「已经做了」的完成式。只认动词层面的确指：将来/意愿的「将删除」「建议删除」
# 不在其中，省得把一句计划当成假话。
_ACTION_CLAIM = re.compile(
    r"(?:已|已经)(?:删除|删掉|移除|清空|创建|新建|生成|修改|改动|写入|覆盖|重命名|移动|"
    r"执行|运行|提交|安装|卸载)"
)
# 只算"动手"的工具：读文件、列目录、搜索成功，不代表用户交代的活干成了。
_ACTION_TOOLS = frozenset(
    {"write_file", "edit_file", "apply_patch", "notebook_edit", "run_shell", "monitor"}
)
NO_ACTION_FACT = "实际：本轮没有任何成功的写操作或命令执行，下文「已…」的动作并未发生。\n"


def _acted_successfully(state: AgentState) -> bool:
    """这一轮有没有真正成功的"动手"动作（写盘 / 跑命令）。"""
    for row in state.get("tool_results") or ():
        if not isinstance(row, dict):
            continue
        if str(row.get("tool") or row.get("tool_name") or "") not in _ACTION_TOOLS:
            continue
        if str(row.get("status") or "") == "ok" and row.get("ok") is not False:
            return True
    return False


def _enforce_action_claim(report: str, state: AgentState) -> str:
    """没动手，就别写成动过手。

    判据是**零成功动作**，不是"模型语气可疑"：只要这一轮有任何一次写盘或命令
    成功返回，正文细节就交给 Verifier 与审查去判，这里一个字都不改——否则
    "改了 3 个文件并跑了测试"这种正常交付会被这句护栏误伤。
    纯问答（没有任何动作声称）同样不动：不是每句话都在报工。
    """
    if not report or _acted_successfully(state):
        return report
    if not _ACTION_CLAIM.search(report):
        return report
    if report.startswith("实际："):
        return report
    return NO_ACTION_FACT + report


def _validation_prompt_block(state: AgentState) -> str:
    fact = _validation_fact(state)
    return f"\n{fact}" if fact else ""


def _report_prompt(state: AgentState, hint: str) -> str:
    """交付提示词：固定两段 + 本次校验的客观事实。"""
    prompt = REPORT_INSTRUCTION + (f"\n本次执行摘要（仅供参考，不要照抄）：{hint}" if hint else "")
    return prompt + _validation_prompt_block(state)


async def _snapshot_changed_paths(state: AgentState, session: AgentSession) -> list[str]:
    """shell 里产生的改动：拿动手前的快照比对一次工作区。

    只在真跑过 shell 时做——纯文件工具任务的改动已经写在回执里，没必要遍历目录；
    快照缺失/不可恢复时返回空，交付数字退回到工具回执的口径，不猜。
    """
    shell_ran = any(
        isinstance(item, dict)
        and item.get("ok")
        and str(item.get("tool") or "") in ("run_shell", "monitor")
        for item in state.get("tool_results") or ()
    )
    snapshot_id = str(state.get("snapshot_id") or "")
    if not snapshot_id:
        snapshot_id = str(getattr(session, "snapshot_id", "") or "")
    root = _workspace_root(session)
    if not shell_ran or not snapshot_id or not root:
        await session.recorder.add(
            "delivery.snapshot_diff",
            "summarize_result",
            {
                "skipped": "no_shell" if not shell_ran else "no_snapshot" if not snapshot_id else "no_root",
                "snapshot_id": snapshot_id,
            },
        )
        return []
    try:
        from blank_api.services.sandbox import SnapshotStore

        changed = await asyncio.to_thread(SnapshotStore().changed_since, snapshot_id, root)
    except Exception as error:  # noqa: BLE001 - 比对失败只是少算，不能让收尾崩掉
        await session.recorder.add(
            "delivery.snapshot_diff",
            "summarize_result",
            {"snapshot_id": snapshot_id, "failed": f"{error.__class__.__name__}: {error}"[:200]},
        )
        return []
    kept = [
        str(path)
        for path in changed
        if str(path).strip()
        and not _in_scratchpad(str(path))
        and not str(path).replace("\\", "/").startswith(".blank/")
    ]
    await session.recorder.add(
        "delivery.snapshot_diff",
        "summarize_result",
        {"snapshot_id": snapshot_id, "count": len(kept), "changed": kept[:50]},
    )
    return kept


async def _quarantine_scratch(state: AgentState, session: AgentSession, node: str) -> AgentState:
    """收尾前把本轮新建的临时验证脚本挪进 ``.blank/scratchpad``。

    只移动，不删除：guardian 拒绝 ``del``/``rm`` 是对的，不该为了让清场跑通去放宽它。
    两条保护：只碰本轮 change_type=created 的文件；如果本轮新建的全是这类脚本，
    说明它可能就是交付物（用户点的「写个 verify 脚本」），那就不动。
    返回用于交付事实的 state 副本：被挪走的文件不再算改动。
    """
    results = list(state.get("tool_results") or [])
    created = [
        str((item.get("data") or {}).get("path"))
        for item in results
        if isinstance(item, dict) and item.get("ok")
        and (item.get("data") or {}).get("change_type") == "created"
        and (item.get("data") or {}).get("path")
    ]
    root = getattr(getattr(session, "context", None), "root", None)
    if not created or not root:
        return state
    from blank_api.services.tools.shell import _is_scratch_name, quarantine_scratch_files

    def _name(path: str) -> str:
        return str(path).replace("\\", "/").rsplit("/", 1)[-1]

    if all(_is_scratch_name(_name(path)) for path in created):
        return state
    moved = await asyncio.to_thread(quarantine_scratch_files, root, created, [])
    if not moved:
        return state
    await session.recorder.add(
        "workspace.quarantined",
        node,
        {"moved": [{"path": rel, "to": str(dest)} for rel, dest in moved]},
    )
    moved_paths = {rel for rel, _ in moved}
    # 交付判定要区分"文件被 harness 挪走"（不算改动）与"文件被人删了"（算改动）。
    # 不记下来的话，两者在指纹里都是 missing，只能二选一地猜。
    session.quarantined_paths = set(getattr(session, "quarantined_paths", set())) | moved_paths
    return {
        **state,
        "tool_results": [
            item for item in results
            if str((item.get("data") or {}).get("path") or "").replace("\\", "/") not in moved_paths
        ],
    }


async def _externalize_workspace_state(
    state: AgentState, session: AgentSession, node: str
) -> dict:
    """收尾前把 harness 自己的状态（备份 / scratchpad）移出交付目录。

    执行期间它们必须留在工作区（沙箱只许写工作区），但任务结束后它们就是
    「用户没要的文件」：玻璃题真机交付目录里 3 个页面文件旁边躺着 21 个
    ``.blank_backups/<task>/*``。只移动不删除，落点写进事件，可复查。
    清理失败不改判任务，但必须可见。
    """
    root = getattr(getattr(session, "context", None), "root", None)
    task_id = getattr(getattr(session, "context", None), "task_id", "") or ""
    if not root:
        return {}
    from blank_api.services.agent.workspace_state import externalize

    try:
        outcome = await asyncio.to_thread(externalize, root, task_id)
    except OSError as exc:
        await session.recorder.add(
            "workspace.state_externalize_failed",
            node,
            {"reason": f"{exc.__class__.__name__}: {exc}"},
        )
        return {}
    if outcome.get("moved"):
        await session.recorder.add("workspace.state_externalized", node, outcome)
    return outcome


def _list_only_summary(state: AgentState) -> str:
    """只列文件的任务：直接用工具回执拼清单，不再让模型改写一遍。

    模型很容易把「列文件」写成「这个目录是做什么的」；工具已经拿到了准确
    路径，收尾再让它总结只会多一次调用、还可能漏项。这里取最完整的一次
    ``list_files``（没有就退到 ``glob``），按层级输出 Markdown 列表。
    """
    results = [item for item in (state.get("tool_results") or []) if isinstance(item, dict)]
    best: list[dict] = []
    for item in results:
        if not item.get("ok") or str(item.get("tool") or "") != "list_files":
            continue
        files = (item.get("data") or {}).get("files") or []
        if isinstance(files, list) and len(files) > len(best):
            best = [entry for entry in files if isinstance(entry, dict)]
    if best:
        lines = ["工作区文件：", ""]
        for entry in best:
            path = str(entry.get("path") or entry.get("name") or "").replace("\\", "/")
            name = str(entry.get("name") or path.rsplit("/", 1)[-1])
            depth = max(0, path.count("/"))
            suffix = "/" if entry.get("is_dir") else ""
            size = entry.get("size")
            size_note = f"（{size} 字节）" if isinstance(size, int) and size >= 0 and not suffix else ""
            lines.append(f"{'  ' * depth}- `{name}{suffix}`{size_note}")
        return "\n".join(lines)

    paths: list[str] = []
    for item in results:
        if not item.get("ok") or str(item.get("tool") or "") != "glob":
            continue
        files = (item.get("data") or {}).get("files") or []
        if isinstance(files, list) and len(files) > len(paths):
            paths = [str(path) for path in files if str(path).strip()]
    if paths:
        return "工作区文件：\n\n" + "\n".join(f"- `{path}`" for path in paths)
    return ""


async def _summarize_result_body(state: AgentState, session: AgentSession) -> AgentState:
    node = "summarize_result"
    await session.recorder.add("node.started", node, {})
    # 子代理默认后台跑：在写交付之前先等一段时间，别让它们的结论被收尾的 aclose 取消掉。
    settle = await _settle_background_subagents(session)
    settle_block = render_subagent_settlement(settle)
    settle_note = _subagent_settle_note(settle)
    results: list[dict] = []
    raw = str(state.get("summary") or "") or _last_assistant_text(state.get("messages") or [])
    if not state.get("tool_results") and not state.get("direct_answer"):
        raw = _first_answer_text(state.get("messages") or []) or raw

    if getattr(session, "list_only", False):
        text = _list_only_summary(state)
        if text:
            await session.recorder.add(
                "delivery.recorded", node, {"mode": "list_only", "chars": len(text)}
            )
            return {"summary": text, "acceptance_results": []}

    if state.get("direct_answer"):
        # 已经在 intent 阶段答完了。这里不再拉模型改写——它只会把答案换成一段
        # 「我做了哪些判断」的元描述，用户看到的就不再是答案本身。
        text = normalize_answer(raw) or "已收到，没有需要额外说明的内容。"
        await session.recorder.add("delivery.recorded", node, {"mode": "answer", "chars": len(text)})
        return {
            "summary": _enforce_no_false_claim(text, state),
            "acceptance_results": [
                {"criterion": item, "covered": False, "evidence": "纯问答任务，未涉及工作区操作"}
                for item in session.acceptance_criteria
            ],
        }

    if state.get("readonly") or session.readonly:
        # 只读调研交付的是判断，不是工作汇报。套「结论 / 下一步」两段会让它写成
        # 「已查看 3 个文件」——那正是用户不想读的东西，依据条里已经有这些了。
        hint = _last_assistant_text(state.get("messages") or [])[:1500]
        prompt = (
            ADVISE_INSTRUCTION
            + (f"\n你自己调研时的最后一段话（可以据此收口）：{hint}" if hint else "")
            + (f"\n{settle_block}" if settle_block else "")
        )
        try:
            ask = await session.ask(state, prompt, node)
            text = normalize_answer(ask["text"])
            usage = merge_usage(state.get("usage") or {}, ask["usage"])
            mode = "advice"
        except ModelError:
            text = normalize_answer(hint)
            usage = state.get("usage") or {}
            mode = "fallback"
        await session.recorder.add("delivery.recorded", node, {"mode": mode, "chars": len(text)})
        return {
            "summary": _enforce_no_false_claim(
                _with_subagent_note(text or "没看到能支撑判断的东西，需要你指个方向。", settle_note),
                state,
            ),
            "acceptance_results": [
                {"criterion": item, "covered": False, "evidence": "只做调研，未改动工作区"}
                for item in session.acceptance_criteria
            ],
            "usage": usage,
        }

    # 执行型任务：交付文本固定两段（结论 / 下一步）。
    # 有验收条件时把验收判断并进同一次调用，省一轮往返也省一次费用。
    delivery_state = await _quarantine_scratch(state, session, node)
    await _externalize_workspace_state(delivery_state, session, node)
    # shell 里复制/生成的文件不在工具回执里，收尾前对快照比对一次；
    # 文本、结构化负载与闭合记录共用这一份清单，三处不能各算一套。
    extra_paths = await _snapshot_changed_paths(delivery_state, session)
    hint = raw.strip()[:1200]
    if session.acceptance_criteria:
        # 把计划进度一并给它：验收不通过时最常见的形态是"某一步压根没做"，
        # 而交付文本里那种空洞的"已完成"看不出来。给了步骤状态它才对得上。
        plan_steps = list(state.get("plan_steps") or [])
        plan_block = ""
        if plan_steps:
            plan_block = "\n当前计划进度（用来判断验收条件是否真的满足）：\n" + "\n".join(
                f"- [{step.get('status')}] {step.get('step')}"
                + (f"（证据：{step.get('evidence')}）" if step.get("evidence") else "")
                for step in plan_steps
            )
        links_block = ""
        linked = [
            item for item in session.acceptance_links if isinstance(item, dict)
        ]
        if linked:
            by_field = {str(item.get("id") or ""): item for item in linked}
            lines = []
            for index, criterion in enumerate(session.acceptance_criteria, start=1):
                ref = next(
                    (item for item in by_field.values() if item.get("criterion") == criterion),
                    None,
                )
                step_ids = [str(sid) for sid in ((ref or {}).get("step_ids") or [])]
                if not step_ids:
                    continue
                names = [
                    str(step.get("step") or "")
                    for step in plan_steps
                    if str(step.get("id") or "") in step_ids
                ]
                if names:
                    lines.append(f"- 验收 {index}「{criterion}」依赖步骤：{'；'.join(names)}")
            if lines:
                links_block = "\n验收条件与步骤的对应关系：\n" + "\n".join(lines)

        prompt = (
            REPORT_INSTRUCTION
            + "\n同时逐项判断验收条件是否已验证。只输出 JSON："
            + '{"report": "按上面三段写的交付说明", "acceptance": [{"criterion": "原文", "covered": true, "evidence": "证据"}]}'
            + "\n验收条件：\n"
            + "\n".join(f"- {item}" for item in session.acceptance_criteria)
            + plan_block
            + links_block
            + (f"\n本次执行摘要（仅供参考，不要照抄）：{hint}" if hint else "")
            + (f"\n{settle_block}" if settle_block else "")
            + _validation_prompt_block(state)
        )
        link_by_criterion = {
            str(item.get("criterion") or ""): item
            for item in session.acceptance_links
            if isinstance(item, dict)
        }
        # 验收结论要的是 JSON；模型偶尔会回一段散文或 Markdown 围栏。旧实现
        # 一次解析失败就把全部验收标成 covered=False——T02 真机就是这么从
        # “能核对”掉成“四项全没覆盖”的。先按同一份内容重试一次（只换一句更硬的
        # 格式要求），两次都拿不到才记为**未判定**，不冒充“没覆盖”。
        retry_suffix = (
            "\n上一次输出不是合法 JSON 或缺少 acceptance 字段。"
            "这次只输出一个 JSON 对象，不要 Markdown 代码围栏、不要解释。"
        )
        parsed: dict | None = None
        ask_usage: dict = {}
        for attempt in range(2):
            try:
                ask = await session.ask(state, prompt + (retry_suffix if attempt else ""), node)
                ask_usage = merge_usage(ask_usage, ask["usage"])
                candidate = _extract_json(ask["text"])
                if not isinstance(candidate, dict):
                    raise ValueError("验收结论不是 JSON 对象")
                if "acceptance" not in candidate:
                    raise ValueError("验收结论缺少 acceptance 字段")
                parsed = candidate
                break
            except (ModelError, ValueError, json.JSONDecodeError):
                parsed = None
                continue

        if parsed is None:
            results = [
                {
                    "criterion": item,
                    "covered": None,
                    "evidence": "模型未返回可解析的验收结论，未判定",
                }
                for item in session.acceptance_criteria
            ]
            report = as_report(raw)
            text = _delivery_text(report, delivery_state, session, extra_paths)
            await session.recorder.add(
                "delivery.recorded",
                node,
                _delivery_payload(report, delivery_state, "fallback", text, session, extra_paths),
            )
            await _write_closure(
                session, delivery_state, report, results, node=node, extra_paths=extra_paths
            )
            return {
                "summary": _enforce_no_false_claim(
                    _validation_note(
                        _with_subagent_note(
                            _with_placeholder_note(text, session, state), settle_note
                        ),
                        state,
                    ),
                    state,
                ),
                "acceptance_results": results,
                "usage": merge_usage(state.get("usage") or {}, ask_usage),
            }

        report = as_report(str(parsed.get("report") or parsed.get("summary") or ""))
        returned = parsed.get("acceptance") or []
        by_text = {
            str(item.get("criterion") or "").strip(): item
            for item in returned
            if isinstance(item, dict)
        }
        for criterion in session.acceptance_criteria:
            match = by_text.get(criterion.strip()) or next(
                (item for text, item in by_text.items() if criterion.strip() in text), None
            )
            link = link_by_criterion.get(criterion) or {}
            results.append(
                {
                    "criterion": criterion,
                    "covered": bool(match and match.get("covered")),
                    "evidence": str((match or {}).get("evidence") or ""),
                    # 把引用带回去：验收没过时界面能直接指到"第 3 步"，而不是干巴巴一句失败。
                    "criterion_id": str(link.get("id") or ""),
                    "milestone_id": str(link.get("milestone_id") or ""),
                    "step_ids": [str(sid) for sid in (link.get("step_ids") or [])],
                }
            )
        text = _delivery_text(report, delivery_state, session, extra_paths)
        await session.recorder.add(
            "delivery.recorded",
            node,
            _delivery_payload(report, delivery_state, "report", text, session, extra_paths),
        )
        await _write_closure(
            session, delivery_state, report, results, node=node, extra_paths=extra_paths
        )
        return {
            "summary": _enforce_no_false_claim(
                _validation_note(
                    _with_subagent_note(
                        _with_placeholder_note(text, session, state), settle_note
                    ),
                    state,
                ),
                state,
            ),
            "acceptance_results": results,
            "usage": merge_usage(state.get("usage") or {}, ask_usage),
        }

    prompt = _report_prompt(state, hint) + (f"\n{settle_block}" if settle_block else "")
    try:
        ask = await session.ask(state, prompt, node)
        report = as_report(ask["text"])
        usage = merge_usage(state.get("usage") or {}, ask["usage"])
        mode = "report"
    except ModelError:
        report = as_report(raw)
        usage = state.get("usage") or {}
        mode = "fallback"
    text = _delivery_text(report, delivery_state, session, extra_paths)
    await session.recorder.add(
        "delivery.recorded",
        node,
        _delivery_payload(report, delivery_state, mode, text, session, extra_paths),
    )
    await _write_closure(session, delivery_state, report, node=node, extra_paths=extra_paths)
    return {
        "summary": _enforce_no_false_claim(
            _validation_note(
                _with_subagent_note(
                    _with_placeholder_note(text, session, state), settle_note
                ),
                state,
            ),
            state,
        ),
        "acceptance_results": results,
        "usage": usage,
    }

STOP_HOOK_DEFAULT_CAP = STOP_HOOK_BLOCK_CAP


def _stop_hook_cap() -> int:
    """连续阻断上限：与上游默认值同源，见 hooks.stop_hook_block_cap。"""
    return stop_hook_block_cap()


def _running_background_tasks(session: AgentSession) -> list[dict]:
    """Stop 钩子能看见"还有谁在跑"，否则它没法判断该不该拦这一轮。"""
    runner = getattr(session.context, "subagent_runner", None)
    agents = runner.list_agents() if runner is not None else []
    return [
        {
            "id": str(item.get("agent_id") or ""),
            "description": str(item.get("goal") or "")[:200],
            "status": str(item.get("status") or ""),
        }
        for item in agents
        if str(item.get("status") or "") == "running"
    ]


async def _stop_hook_gate(
    state: AgentState, session: AgentSession, node: str
) -> AgentState | None:
    """交付前问一次 Stop 钩子：它说"先别收"，就带着理由回执行节点继续。

    只认明确阻断：跑坏、超时、不表态都放行（钩子是可选扩展）。连续阻断超过 cap
    （默认 8）时告警并放行——一个永远说"不"的钩子不许把任务拖成死循环。
    返回非空状态表示"这一轮被拦下"，调用方直接把它交给路由。
    """
    last = _last_assistant_text(state.get("messages") or ())
    results = await session.hooks.run(
        "stop",
        "",
        {
            # 钩子作者按上游约定用它防"自己拦自己"：第二次起要为 true。
            "stop_hook_active": int(state.get("stop_blocks") or 0) > 0,
            "last_assistant_message": last[:4000],
            "background_tasks": _running_background_tasks(session),
            "session_crons": [],
        },
        # Stop 在上游属于工具上下文事件，钩子输入里带这一轮的档位。
        effort=session.turn_effort,
    )
    if not results:
        return None
    await session.recorder.add(
        "hook.completed", node, {"event": "stop", "results": [item.as_dict() for item in results]}
    )
    blocked = [item for item in results if item.denied]
    if not blocked:
        await _collect_hook_context(session, node, "stop", "", results)
        return None
    reasons = [item.reason or "钩子要求先别结束这一轮" for item in blocked]
    count = int(state.get("stop_blocks") or 0) + 1
    cap = _stop_hook_cap()
    if count > cap:
        await session.recorder.add(
            "hook.stop_capped",
            node,
            {"blocks": count - 1, "cap": cap, "reason": "；".join(reasons)[:500]},
        )
        return None
    # 理由进下一模型调用的上下文；不写回消息历史，避免同一条在检查点里越积越多。
    session.hook_context.extend(
        {"event": "stop", "tool": "", "text": f"本轮暂不能结束：{reason}"} for reason in reasons
    )
    await session.recorder.add(
        "hook.turn_blocked",
        node,
        {"blocks": count, "cap": cap, "reason": "；".join(reasons)[:500]},
    )
    return {"stop_blocked": True, "stop_blocks": count}


async def summarize_result_node(state: AgentState, session: AgentSession) -> AgentState:
    node = "summarize_result"
    # 在 Stop 钩子之前：钩子把这次收尾拦下来之后，节点会再进一次（stop_blocked 为真），
    # 那时路由给出的解释是"被拦下了"，而这一次的解释是"为什么该收尾了"，两条都要留。
    await emit_transition(session, node)
    blocked = await _stop_hook_gate(state, session, node)
    if blocked is not None:
        return blocked
    result = await _summarize_result_body(state, session)
    # 显式落 False：state 是合并语义，上一轮被拦下的 True 不清掉会让路由永远回执行。
    # 计数也归零：这一轮钩子已经放行，下一次再被拦属于新的一串（stop_hook_active 随之复位）。
    result["stop_blocked"] = False
    result["stop_blocks"] = 0
    return result
