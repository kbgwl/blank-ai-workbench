"""验证节点：测试通道、机器判据与前端自检。

从 graph.py 抽出；图通过 nodes.validation 导入。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from langgraph.types import interrupt

from blank_api.services.agent.approval import approval_identity, approval_ttl_seconds
from blank_api.services.agent.gates import _apply_goal_checks, _apply_ui_verification_gate
from blank_api.services.agent.planner import repair_hint as build_repair_hint, revise_plan
from blank_api.services.agent.session import AgentSession
from blank_api.services.agent.state import AgentState
from blank_api.services.agent.transitions import _decision, emit_transition
from blank_api.services.agent.validation_facts import (
    _changed_paths,
    _environment_blocked,
    _fingerprints,
    _mutated_after,
    _mutation_count,
    _self_run_validation,
    _skipped_validation,
    _test_command_detected,
    _tests_were_working,
)
from blank_api.services.permissions import (
    ASK,
    approval_options,
    parse_decision,
    tool_grant_too_wide,
)
from blank_api.services.tools.base import approval_key
from blank_api.services.tools.gateway import sandbox_backend_event_field

async def _ask_run_tests_approval(
    session: AgentSession, node: str, decision
) -> tuple[bool, dict[str, str]]:
    """校验通道的 run_tests 审批中断：与主循环审批门同一张卡、同一条决定通道。

    修改过工作区之后的自动校验也属于「执行命令」，没批准就是没跑。以前校验
    直接调网关，拿到 awaiting_approval 只能跳过校验收场——任务照样 succeeded，
    证据里挂着一条永远不会消失的「待审批」，用户批与不批都改变不了这个结局
    （benchmark coding-036 实测抓到）。中断位置在 run_validation 节点内，与
    execute_action 的审批门各占一个中断位，恢复值按位置回放不会串味。

    重放安全性：批准先记进会话权限再执行；节点重放时 decide 直接放行，
    不会二次走到中断，测试也只执行一次。

    2026-11-08 真机抓到这条通道产出的卡**一个身份字段都没有**：证据包里
    approval_id / tool_call_id / arguments_hash / resource_path 全空，审批 API
    的精确匹配被 `if provided and identity` 整段跳过，退回「任务里当前那张卡」。
    主循环那条路早就带身份，两组审批测试也只测了主循环，所以一直没红。
    身份与有效期必须与主循环同源，不能各写一份。
    """
    name = "run_tests"
    arguments: dict = {}
    fingerprint = approval_key(name, arguments)
    # 校验阶段没有模型调用 id，用「本轮 trace + 节点」当定址键。
    # **不能用 run_id**：中断前是 AgentRun 的 UUID，审批恢复后 runtime 传的是
    # `task:<id>:attempt:1`，两次算出的 approval_id 会不一样——真机实测
    # required=apr-31648be1…、granted/tool.*=apr-ca6c5025…，同一张卡的身份断成两截。
    # trace_id 在中断前后恒定（task:…:attempt:N），换一次重试/新任务又会变，
    # 所以既稳得住重放，也不会让旧授权套在新卡上。
    recorder = getattr(session, "recorder", None)
    scope = (
        getattr(recorder, "trace_id", "")
        or getattr(recorder, "run_id", "")
        or "run"
    )
    task_id = str(getattr(getattr(session, "context", None), "task_id", "") or "")
    identity = approval_identity(task_id, f"validation:{scope}:{node}", name, arguments)
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=approval_ttl_seconds())
    ).isoformat()
    answer = interrupt(
        {
            "tool": name,
            "arguments": arguments,
            "risk_level": decision.risk,
            "approval_key": fingerprint,
            **identity,
            "permission_mode": session.permission_mode,
            "permission_rule": decision.rule,
            "approval_options": approval_options(
                name,
                decision.memo,
                tool_scope=decision.tool_scope_allowed
                and not tool_grant_too_wide(name, arguments),
            ),
            "expires_at": expires_at,
            "source": "validation",
        }
    )
    granted, scope = parse_decision(answer)
    if granted:
        session.permissions.remember(name, arguments, scope)
        await session.recorder.add(
            "approval.granted",
            node,
            {
                "tool": name,
                "arguments": arguments,
                "approval_key": fingerprint,
                **identity,
                "scope": scope,
                "expires_at": expires_at,
            },
        )
    else:
        session.permissions.forget(name, arguments, scope)
        await session.recorder.add(
            "approval.denied",
            node,
            {"tool": name, "arguments": arguments, **identity, "scope": scope},
        )
    return granted, identity


async def _run_validation_body(state: AgentState, session: AgentSession) -> AgentState:
    node = "run_validation"
    await session.recorder.add("node.started", node, {})
    await emit_transition(session, node)
    manifest_before = state.get("plan_manifest") or {}
    await session.recorder.add(
        "verification.started",
        node,
        {
            "goal_id": str((state.get("goal_spec") or {}).get("goal_id") or ""),
            "plan_id": str(manifest_before.get("plan_id") or ""),
            "repair_rounds": int(state.get("repair_rounds") or 0),
        },
    )
    results = state.get("tool_results") or []
    executed = [item for item in results if item.get("tool") == "run_tests"]
    # 「先跑测试看到失败，再改代码」是自动修复最常见的顺序。旧逻辑一律取 results 里
    # 最后一条 run_tests，于是校验通道复用了**修之前**那条失败结果：代码已经改对，
    # 任务仍被判「测试未通过」，还会因为「相同失败重复出现」停掉修复回路
    # （v0.10.1 真机验收实测，见 docs/workbuddy-v101-acceptance-report.md §6.5）。
    # 只有发生在最后一次文件改动之后的测试，才能证明**当前**代码是好的。
    if executed and _mutated_after(results, executed[-1]):
        executed = []
    changed = _changed_paths(results)
    if state.get("readonly") or session.readonly:
        # 只读调研里被拒掉的 run_tests 也会出现在 results 里。不在这里提前返回，
        # 它会走进下面的测试判定，拿一个 refused 当失败，然后把整个任务判成没通过。
        validation = _skipped_validation(
            "只读调研，未改动任何文件，无需执行测试", skip_code="readonly"
        )
        await session.recorder.add("validation.completed", node, validation)
        return {"validation": validation}
    # shell 里 copy/生成的文件不在工具回执里：不能因为它没进 changed 就说
    # 「没有改动任何文件」。真机 daily-002 用 python-docx 生成 docx，交付里
    # 却写着「本次没有改动任何文件」，自相矛盾。有成功 shell 就继续往下走，
    # 让「没有测试配置」这类真实原因来收尾。
    shell_ran = any(
        isinstance(item, dict)
        and item.get("ok")
        and str(item.get("tool") or "") in ("run_shell", "monitor")
        for item in results
    )
    if not executed and not changed and not shell_ran:
        # 纯问答/纯排查：没有可校验的产物，直接放行，不要凭空造一条失败
        validation = _skipped_validation(
            "本次没有改动任何文件，无需执行测试", skip_code="no_change"
        )
        await session.recorder.add("validation.completed", node, validation)
        return {"validation": validation}
    if executed:
        last = executed[-1]
        payload = {
            "ok": last.get("status") == "ok",
            "status": last.get("status"),
            "output": last.get("output", ""),
            "data": last.get("data") or {},
        }
    elif (self_run := _self_run_validation(results)) is not None:
        # 本轮最后一次改动之后已经真跑过的测试型命令，就是当前代码的校验证据。
        # 不再为此另起一次 run_tests：重复跑同一件事实在浪费一轮，而且本就没有
        # pytest/package.json 的纯静态页面也跑不出结果。
        payload = {
            "ok": self_run["passed"],
            "status": self_run["status"],
            "message": self_run["command"],
            "output": self_run["output_tail"],
            "data": {
                "command": self_run["command"],
                "exit_code": self_run["exit_code"],
                "summary": self_run["summary"],
                "self_run": True,
            },
        }
    else:
        # 工作区没有可识别的测试配置、本轮也从没跑通过测试：这次 run_tests 注定
        # 只会换回一句「未识别到测试命令」。为它弹审批卡会把已经做完的收尾挂在
        # 最后一步——UI 对比装置实测（runs/ui-ours-events.json seq 160-161）：
        # 10 分钟超时停在最后一个 run_tests 审批上，交付正文为空。
        # 「本轮跑通过、之后配置被改坏」不算这一类，照旧执行并判失败。
        if _test_command_detected(session) is False and not _tests_were_working(results):
            validation = _skipped_validation(
                "工作区没有可识别的测试配置（pytest 配置或 package.json 的 test 脚本）",
                command="run_tests",
                skip_code="no_test_config",
            )
            await session.recorder.add("validation.completed", node, validation)
            return {"validation": validation}
        # 校验通道的 run_tests 与主循环走同一张审批卡：先判定，要批就走中断，
        # 批准后这一次真的会跑。驳回记 skipped 而不是 failed——代码没问题，
        # 是命令没获批，判 failed 会把模型引去「修」一个不存在的 bug。
        validation_identity: dict[str, str] = {}
        validation_tool = session.gateway.get("run_tests")
        if validation_tool is not None:
            validation_decision = _decision(session, validation_tool, {})
            if validation_decision.outcome == ASK:
                granted, validation_identity = await _ask_run_tests_approval(
                    session, node, validation_decision
                )
                if not granted:
                    validation = _skipped_validation(
                        "命令执行未获授权，测试没有执行",
                        command="run_tests",
                        skip_code="not_authorized",
                    )
                    await session.recorder.add("validation.completed", node, validation)
                    return {"validation": validation}
        # 批准后必须有「开始执行」这一半事件，否则前端只看到 granted + completed，
        # 配不上一条完整动作。名字与主循环统一用 tool.requested（前端按它与
        # tool.completed 配对；另造一个 tool.started 会多出一条永远停在 running 的卡）。
        await session.recorder.add(
            "tool.requested",
            node,
            {"tool": "run_tests", "arguments": {}, **validation_identity},
        )
        payload = await session.gateway.execute("run_tests", {}, session.context, node)
        await session.recorder.add(
            "tool.completed",
            node,
            {
                "tool": "run_tests",
                "status": payload.get("status"),
                "ok": payload.get("ok"),
                # 带 id 才能把这次测试和台账里那一行对上：证据包靠它贴回执行边界，
                # 「测试到底在哪跑的」是用户最关心的一条，不能只留给主循环那一路。
                "tool_call_id": payload.get("tool_call_id"),
                # 原因也要落进这条事件：验证路径原先只记 status/ok，超时的卡片在时间线上
                # 只剩一个空壳（界面上就是一个 `{}`），用户和模型都不知道发生了什么。
                "summary": str(payload.get("message") or payload.get("output") or "")[:500],
                "command": (payload.get("data") or {}).get("command") or "run_tests",
                **validation_identity,
                **sandbox_backend_event_field(payload),
            },
        )
    data = payload.get("data") or {}
    status = str(payload.get("status") or "ok")
    hint = str(payload.get("message") or payload.get("output") or "")
    # 本轮改过文件、且之前真的跑通过测试时，这不是「环境本来没配测试」，
    # 是这一轮把配置改坏了。不能 skipped：skipped 会直接 summarize → resolve_status
    # 判 succeeded，于是「页面未修好 / 请从备份恢复」的交付文本配上一个绿色成功。
    # 落到下面的正常 error 构造：预算没耗尽就进修复回路，耗尽也至少判 failed。
    config_broken_by_this_run = (
        status == "error"
        and "未识别到测试命令" in hint
        and bool(changed)
        and _tests_were_working(results)
    )
    if status == "error" and "未识别到测试命令" in hint and not config_broken_by_this_run:
        # 工作区里根本没有 pytest 配置，也没有 package.json 的 test 脚本。
        # 这不是「代码没通过测试」，是「没有测试可跑」：判 failed 会让用户去翻
        # 一堆刚改好的代码，还会把「已批准并执行的 run_tests」误读成没同意。
        validation = _skipped_validation(
            "工作区没有可识别的测试配置（pytest 配置或 package.json 的 test 脚本），本次未做自动化校验",
            command=data.get("command") or "run_tests",
            output_tail=hint[-2000:],
            skip_code="no_test_config",
        )
        await session.recorder.add("validation.completed", node, validation)
        return {"validation": validation}
    if status == "skipped":
        # 工具自己判定「这次跑不了」（典型：Go 项目，而本机没有 go 工具链）。
        # 必须把工具给的 reason 带出来：收尾文案会读它，不能让用户只看到一句
        # 空泛的「未做自动化校验」，然后自己翻证据包才知道缺的是 Go。
        if data.get("no_tests_collected"):
            tool_skip_code = "no_tests_collected"
        elif data.get("missing_test_runner"):
            tool_skip_code = "toolchain_missing"
        else:
            tool_skip_code = ""
        validation = _skipped_validation(
            str(data.get("skipped_reason") or payload.get("message") or "")
            or "本次没有执行自动化校验",
            command=data.get("command") or "run_tests",
            output_tail=str(payload.get("message") or payload.get("output") or "")[-2000:],
            skip_code=tool_skip_code,
        )
        await session.recorder.add("validation.completed", node, validation)
        return {"validation": validation}
    if status == "awaiting_approval":
        # 工具在等你批准，不是失败。判成 failed 的代价是双倍的：模型会去"修复"
        # 一个不存在的问题——重试同一个需要审批的工具、再等、再判失败，直到步数
        # 耗尽；最后整个任务还被记成「测试未通过」，前面做过的全部作废。
        validation = _skipped_validation(
            "测试在等待你批准，本次未执行；批准后重跑即可拿到结论",
            command=data.get("command") or "run_tests",
            output_tail=str(payload.get("message") or payload.get("output") or "")[-2000:],
            skip_code="awaiting_approval",
        )
        await session.recorder.add("validation.completed", node, validation)
        return {"validation": validation}
    if status in ("denied",) or _environment_blocked(payload):
        # 安全策略不允许执行命令、用户驳回了审批、或者本机沙箱/解释器根本起不来。
        # 这三件都是配置/环境问题，不是代码问题：记成 failed 会让任务被判
        # 「测试未通过」，用户会去翻代码，而真正该做的是改设置或装依赖。
        reason = (
            "命令执行未获授权，本次未做自动化校验"
            if status == "denied"
            else "测试没能执行（运行环境不可用），本次未做自动化校验"
        )
        validation = _skipped_validation(
            reason,
            command=data.get("command") or "run_tests",
            output_tail=str(payload.get("message") or payload.get("output") or "")[-2000:],
            skip_code="not_authorized" if status == "denied" else "env_unavailable",
        )
        await session.recorder.add("validation.completed", node, validation)
        return {"validation": validation}
    validation = {
        "command": data.get("command") or "run_tests",
        "passed": status == "ok",
        "status": status,
        "exit_code": data.get("exit_code"),
        "timeout_seconds": data.get("timeout_seconds"),
        "summary": data.get("summary") or {},
        "output_tail": str(payload.get("output") or payload.get("message") or "")[-2000:],
        # 盖戳：这条校验是在「已经发生过几次成功写动作」与「覆盖了哪几个文件」时跑的。
        # 收尾时两个都要比：计数答「之后又写过没有」，指纹答「覆盖的文件还是不是那版」。
        # 只用计数会漏掉 shell / 格式化器这类不经文件工具结果的写入；只用指纹会漏掉
        # 「改的是同一批文件但内容已不同」之外的场景（例如新增文件）。
        "covered_mutations": _mutation_count(state.get("tool_results") or []),
        # 旧字段保留：已落库的记录里会有它，交付时仍按它兜底。
        "covered_results": len(state.get("tool_results") or []),
        # 被这次校验覆盖的改动文件。序号能回答「有没有过期」，文件集才能回答
        # 「这条校验验的是什么」。两个都留，别用一个去替代另一个。
        "covered_files": sorted(set(_changed_paths(state.get("tool_results") or []))),
        "covered_fingerprint": _fingerprints(
            str(getattr(getattr(session, "context", None), "root", "") or ""),
            sorted(set(_changed_paths(state.get("tool_results") or []))),
        ),
    }
    if data.get("self_run"):
        # 证据来源要能区分：run_tests 与「模型自己跑通的测试命令」在审计上是两件事。
        validation["source"] = "self_run"
    if config_broken_by_this_run:
        # 让事件、证据页、交付文本都能说清「为什么这次不能算没测试」：
        # 不是环境缺配置，是本轮把原本能跑的配置改坏了。
        validation["broken_by_this_run"] = True
        validation["output_tail"] = (
            "本轮改动后测试命令无法识别（改动前曾跑通过测试）：" + validation["output_tail"]
        )[-2000:]
    await session.recorder.add("validation.completed", node, validation)
    update: AgentState = {"validation": validation}
    if validation["passed"]:
        rounds_done = int(state.get("repair_rounds") or 0)
        if rounds_done > 0:
            await session.recorder.add(
                "repair.completed", node, {"rounds": rounds_done, "passed": True}
            )
        return update

    # v165 §7：失败不等用户催，先把计划改版 + 写系统侧修复指令，再回执行节点。
    # 指令走 hook_context（只进下一次模型调用、不写回历史），用户原话一个字不改。
    rounds = int(state.get("repair_rounds") or 0) + 1
    update["repair_rounds"] = rounds
    failure = {
        "kind": "test_timeout" if status == "timeout" else ("test_failed" if status in ("failed", "error") else "validation_failed"),
        "detail": str(validation.get("output_tail") or hint)[:160],
    }
    if status == "timeout":
        # 超时的修法不是"改代码"，是"换一条能在单次调用里跑完的验证路径"：
        # 把 kind 分开，改版步骤才会指向缩小范围/后台跑，而不是再修一遍代码。
        failure["detail"] = f"验证命令超时未跑完：{validation.get('command')}"[:160]
    manifest = revise_plan(state.get("plan_manifest"), failure=failure, repair_round=rounds)
    update["plan_manifest"] = manifest
    await session.recorder.add(
        "verification.failed",
        node,
        {
            "round": rounds,
            "status": status,
            "reason": failure["detail"],
            "plan_revision": manifest.get("revision"),
        },
    )
    if manifest.get("exhausted") or manifest.get("no_new_evidence"):
        # §4.4：相同失败重复出现 / 改版到上限，都没有新证据，不能再回执行节点空转。
        await session.recorder.add(
            "repair.stopped", node, {"round": rounds, "reason": manifest.get("revision_reason")}
        )
        return update
    instruction = build_repair_hint(failure, rounds)
    update["repair_hint"] = instruction
    # 老测试的 _Session 替身没有 hook_context；拿不到就只留 state 里的指令，
    # 不为了注入把整个验证节点打断（真实 AgentSession 一定有这个列表）。
    hook_notes = getattr(session, "hook_context", None)
    if isinstance(hook_notes, list):
        hook_notes.append({"event": "repair.started", "tool": "", "text": instruction})
    await session.recorder.add(
        "repair.started",
        node,
        {"round": rounds, "reason": failure["detail"], "plan_revision": manifest.get("revision")},
    )
    return update


async def run_validation_node(state: AgentState, session: AgentSession) -> AgentState:
    """既有验证流程 + 可执行验收判据 + 前端浏览器自检。

    测试/超时/跳过仍由 ``_run_validation_body`` 判；之后再看目标里的
    ``done_checks``。判据没过时把 validation 改成 failed，路由就会回到
    execute_action，模型拿着 `repair.started` 的指令去补——这正是
    「未过时自动回到执行节点补齐」的接线，而不是只把状态改成失败。
    """
    update = await _run_validation_body(state, session)
    update = await _apply_goal_checks(state, session, update)
    return await _apply_ui_verification_gate(state, session, update)
