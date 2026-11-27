"""验证节点的硬门禁：可执行验收判据与前端 browser_check 自检。

这两个门禁只做「把事实变成 validation 状态」与「记事件/发修复指令」，
不依赖图路由；从 graph.py 抽出来，让门禁判据独立可测。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from blank_api.services.agent.planner import repair_hint as build_repair_hint
from blank_api.services.agent.ui_gate import (
    _browser_rows_after_last_ui_change,
    _browser_unavailable,
    _ui_changed_paths,
    _ui_verification_problem,
)
from blank_api.services.agent.verifier import run_done_checks

MAX_REPAIR_ROUNDS = 3

# 这些判据读的是磁盘事实，可以在验证节点当场跑；`page` 依赖 browser_check 的回执，
# `command` 依赖本轮真跑过的命令，它们也由同一个只读函数核对。
_MACHINE_CHECK_TYPES = frozenset(
    {"path_exists", "file_contains", "command", "page", "file_min_chars"}
)


async def _apply_goal_checks(
    state: Any, session: Any, update: Any
) -> Any:
    """把 `file_min_chars` 等机器判据接进验证回路。

    只在没有硬失败（测试已经 failed/timeout/error）时改写 validation：
    那种情况既有修复回路已经会回执行节点，不需要再加一轮计数。
    """
    goal_spec = state.get("goal_spec") or {}
    done_when = [
        str(item).strip() for item in (goal_spec.get("done_when") or []) if str(item).strip()
    ]
    checks = list(goal_spec.get("done_checks") or [])
    if not done_when or not any(
        isinstance(item, dict) and str(item.get("type") or "") in _MACHINE_CHECK_TYPES
        for item in checks
    ):
        return update
    # 只读调研 / 纯问答没有交付物可核对，不能拿“文件不存在”去逼它写。
    if (
        state.get("readonly")
        or getattr(session, "readonly", False)
        or state.get("direct_answer")
    ):
        return update

    validation = dict(update.get("validation") or {})
    root = getattr(getattr(session, "context", None), "root", None)
    results = run_done_checks(done_when, checks, state.get("tool_results") or [], root)
    validation["goal_checks"] = results
    update["validation"] = validation
    failed = [item for item in results if item.get("status") == "failed"]
    if not failed:
        return update
    if str(validation.get("status") or "") in ("failed", "timeout", "error"):
        # 测试已经失败：既有修复回路会回执行节点；这里只把判据事实附上。
        return update

    detail = "；".join(
        f"{item.get('text') or ''}（{item.get('evidence') or ''}）" for item in failed[:3]
    )
    validation["status"] = "failed"
    validation["passed"] = False
    validation["command"] = "goal_check"
    validation["exit_code"] = None
    validation["output_tail"] = ("验收判据没过：" + detail)[-2000:]
    update["validation"] = validation
    rounds = int(state.get("repair_rounds") or 0) + 1
    update["repair_rounds"] = rounds
    await session.recorder.add(
        "goal.check_failed",
        "run_validation",
        {"round": rounds, "failed": failed[:5], "checks": results},
    )
    if rounds > MAX_REPAIR_ROUNDS:
        return update
    instruction = build_repair_hint({"kind": "goal_check_failed", "detail": detail}, rounds)
    update["repair_hint"] = instruction
    hook_notes = getattr(session, "hook_context", None)
    if isinstance(hook_notes, list):
        hook_notes.append({"event": "repair.started", "tool": "", "text": instruction})
    await session.recorder.add(
        "repair.started",
        "run_validation",
        {"round": rounds, "reason": detail, "kind": "goal_check_failed"},
    )
    return update


async def _apply_ui_verification_gate(
    state: Any, session: Any, update: Any
) -> Any:
    """前端交付必须带「最新代码上跑过且通过」的 browser_check 回执。

    提示词里写了"交付前用 browser_check"不够——模型可以跳过，任务照样 succeeded。
    这里把要求变成机器闸门：改了页面/前端文件却没有改完之后的检查，或检查报错，
    验证判失败并回执行节点修复。它不依赖模型自己写 done_when；写歪了也逃不掉。
    """
    goal_spec = state.get("goal_spec") or {}
    if state.get("readonly") or getattr(session, "readonly", False) or state.get("direct_answer"):
        return update
    validation = dict(update.get("validation") or {})
    if str(validation.get("status") or "") in ("failed", "timeout", "error"):
        # 测试/goal_check 已经判失败，既有回路会回执行节点，不重复计数。
        return update
    results = state.get("tool_results") or []
    root = getattr(getattr(session, "context", None), "root", None)
    objective = str(goal_spec.get("objective") or "")
    ui_paths = _ui_changed_paths(results, root, objective)
    if not ui_paths:
        return update

    browser_rows = _browser_rows_after_last_ui_change(results, ui_paths)
    unavailable = _browser_unavailable(browser_rows)
    if unavailable:
        # 本机没有浏览器/node 时，这不是交付缺陷：如实记「未验」并保留自动化测试结论。
        validation["ui_check"] = {"status": "unavailable", "reason": unavailable}
        update["validation"] = validation
        await session.recorder.add(
            "ui.check_unavailable",
            "run_validation",
            {"files": ui_paths[:10], "reason": unavailable},
        )
        return update
    if not browser_rows and root is not None:
        # 模型完全没跑 browser_check：验证节点自己起一个最小服务做页面冒烟。
        # 这是兜底，不是替代交互验收；失败仍按原闸门交回修复。
        from blank_api.services.agent.ui_smoke import auto_ui_check

        smoke = await auto_ui_check(Path(root))
        if smoke.get("status") == "passed":
            validation["ui_check"] = {
                "status": "passed",
                "auto": True,
                "files": ui_paths[:10],
                "url": str(smoke.get("url") or ""),
                "asserts": int(smoke.get("asserts") or 0),
                "steps": int(smoke.get("steps") or 0),
            }
            update["validation"] = validation
            await session.recorder.add(
                "ui.check_auto_passed",
                "run_validation",
                {
                    "files": ui_paths[:10],
                    "url": str(smoke.get("url") or ""),
                    "asserts": int(smoke.get("asserts") or 0),
                    "steps": int(smoke.get("steps") or 0),
                },
            )
            return update
    problem, data = _ui_verification_problem(browser_rows, ui_paths)
    if not problem:
        validation["ui_check"] = {
            "status": "passed",
            "files": ui_paths[:10],
            "url": str(data.get("url") or ""),
            "asserts": len(data.get("asserts") or []),
            "steps": len(data.get("steps") or []),
        }
        update["validation"] = validation
        await session.recorder.add(
            "ui.check_passed",
            "run_validation",
            {
                "files": ui_paths[:10],
                "url": str(data.get("url") or ""),
                "asserts": len(data.get("asserts") or []),
                "steps": len(data.get("steps") or []),
            },
        )
        return update

    validation["status"] = "failed"
    validation["passed"] = False
    validation["command"] = "ui_check"
    validation["exit_code"] = None
    validation["output_tail"] = ("前端自检没过：" + problem)[-2000:]
    update["validation"] = validation
    rounds = int(state.get("repair_rounds") or 0) + 1
    update["repair_rounds"] = rounds
    update["ui_repair_rounds"] = int(state.get("ui_repair_rounds") or 0) + 1
    await session.recorder.add(
        "ui.check_failed",
        "run_validation",
        {"round": rounds, "files": ui_paths[:10], "detail": problem[:500]},
    )
    if rounds > MAX_REPAIR_ROUNDS:
        return update
    instruction = build_repair_hint({"kind": "ui_unverified", "detail": problem}, rounds)
    update["repair_hint"] = instruction
    hook_notes = getattr(session, "hook_context", None)
    if isinstance(hook_notes, list):
        hook_notes.append({"event": "repair.started", "tool": "", "text": instruction})
    await session.recorder.add(
        "repair.started",
        "run_validation",
        {"round": rounds, "reason": problem[:500], "kind": "ui_unverified"},
    )
    return update
