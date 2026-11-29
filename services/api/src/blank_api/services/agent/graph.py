"""LangGraph plan / act / observe workflow for a Task."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import json
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as dc_replace
from functools import partial
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import httpx

from blank_api.limits import (
    DEFAULT_MAX_STEPS,
    DEFAULT_TOKEN_BUDGET,
    READONLY_MAX_STEPS,
    TOKEN_WRAP_UP_RATIO,
    WRAP_UP_STEPS,
)
from blank_api.services.agent.artifacts import ArtifactStore
from blank_api.services.agent.closure_delivery import (
    _delivery_payload,
    _delivery_text,
    _validation_note,
    _with_placeholder_note,
    _workspace_root,
    _write_closure,
)
from blank_api.services.agent.chat_history import (
    _effort_keyword_text,
    _fork_history,
    _insert_handoff,
    _last_user_text,
    attach_vision_images,
)
from blank_api.services.agent.claims import (
    _VERIFY_CLAIM_RE,
    _enforce_validation_claim,
    _strip_verify_claims,
    _validation_fact,
)
from blank_api.services.agent.delivery_facts import (
    _change_facts,
    _changes_after_validation,
    _deleted_paths,
    _delivery_facts,
    _report_sections,
)
from blank_api.services.agent.gates import (
    MAX_REPAIR_ROUNDS,
    _apply_goal_checks,
    _apply_ui_verification_gate,
)
from blank_api.services.agent.events import EventRecorder
from blank_api.services.agent.scenarios import (
    REFUSAL_TEXT,
    needs_write,
    resolve as resolve_scenario,
)
from blank_api.services.agent import governance
from blank_api.services.agent import remediation
from blank_api.services.agent import workflow as workflow_module
from blank_api.services.agent.live import OutputRelay
from blank_api.services.agent.messages import clock_note, initial_messages
from blank_api.services.agent.model_helpers import (
    FALLBACK_TIMEOUT_SECONDS,
    MAX_BUDGET_RECOVERIES,
    MAX_CONTINUATIONS,
    MAX_THINKING_NUDGES,
    MAX_TOOL_ARGS_SPLIT_RECOVERIES,
    RATE_LIMIT_BASE_DELAY_SECONDS,
    RATE_LIMIT_CODES,
    RATE_LIMIT_MAX_DELAY_SECONDS,
    RATE_LIMIT_RETRIES,
    RESUME_PROMPT,
    THINKING_ONLY_PROMPT,
    TRANSIENT_BASE_DELAY_SECONDS,
    TRANSIENT_MAX_DELAY_SECONDS,
    TRANSIENT_RETRIES,
    TRUNCATED_PROMPT,
    TRUNCATED_TOOL_ARGS_PROMPT,
    _blank_stream_without_reasoning,
    _budget_exhausted_error,
    _continuation_wanted,
    _fallback_budget,
    _fallback_can_help,
    _join_continuation,
    _output_budget_exhausted,
    _rate_limit_delay,
    _rate_limit_may_retry,
    _thinking_nudge_wanted,
    _transient_delay,
    _transient_may_retry,
    _with_continuation,
    _with_thinking_nudge,
)
from blank_api.services.agent.parsing import (
    _extract_json,
    _first_answer_text,
    _last_assistant_text,
    _parse_plan,
    _plan_is_really_answer,
)
from blank_api.services.agent.git_scope import (
    _git_base_sha,
    _git_path_list,
    _git_text,
    _in_scratchpad,
    _render_git_scope,
    _review_git_facts,
    _scope_relative,
    _short_sha,
)
from blank_api.services.agent.validation_facts import (
    MUTATING_TOOLS,
    _changed_paths,
    _environment_blocked,
    _fingerprints,
    _is_mutation,
    _is_test_command,
    _mutation_count,
    _mutated_after,
    _self_run_validation,
    _skipped_validation,
    _test_command_detected,
    _tests_were_working,
)
from blank_api.services.agent.recovery import (
    rewind_gate_settlement,
    rewind_plan_for_gate,
    settlement_records,
)
from blank_api.services.agent.review import (
    _review_done_when,
    _review_scope,
    _review_scope_detail,
    _same_criterion,
)
from blank_api.services.agent.prompts import (
    CODING_INSTRUCTIONS,
    DAILY_PROMPT,
    STYLE_PROMPT,
    SYSTEM_PROMPT,
    _SYSTEM_HEAD,
    _SYSTEM_TAIL,
    compose_system_prompt,
    compose_system_prompt_parts,
    compose_system_prompt_parts_sizes,
)
from blank_api.services.agent.progress import ProgressSentinel
from blank_api.services.agent.speculation import (
    _SPECULATIVE_TOOLS,
    _DeferredReads,
    _clear_speculation,
    _speculation_key,
    _speculative_read,
    _start_speculation,
    _take_speculation,
)
from blank_api.services.agent.approval import (
    approval_identity,
    approval_resource_path,
    approval_ttl_seconds,
)
from blank_api.services.agent.nodes.execute import (
    DEEP_THINK_TOKENS,
    MAX_REMEDIATION_ROUNDS,
    OVERFLOW_KEEP,
    _PlannedCall,
    _append_tool_response,
    _approval_gate,
    _assumption_key,
    _collect_hook_context,
    _denial_reason,
    _execute_all,
    _overflow_writer,
    _plan_fact_gate,
    _remember_assumptions,
    _settle_fact_gate,
    _tightened_input,
    execute_action_node,
    think_overrun_note,
)
from blank_api.services.agent.builder import (
    MAX_REVIEW_ROUNDS,
    build_agent_graph,
    edge,
    route_after_act,
    route_after_plan,
    route_after_review,
    route_after_summarize,
    route_after_validation,
)
from blank_api.services.agent.nodes.plan import create_plan_node
from blank_api.services.agent.nodes.validation import (
    _ask_run_tests_approval,
    _run_validation_body,
    run_validation_node,
)
from blank_api.services.agent.transitions import _decision, emit_transition
from blank_api.services.agent.nodes.review import review_result_node
from blank_api.services.agent.nodes.summarize import (
    _stop_hook_gate,
    summarize_result_node,
    NO_ACTION_FACT,
    _enforce_no_false_claim,
    _list_only_summary,
    _quarantine_scratch,
    _summarize_result_body,
)
from blank_api.services.agent.session import (
    EMPTY_RESPONSE_NUDGE,
    AgentSession,
    _never_cancelled,
)
from blank_api.services.agent.session_actions import (
    drain_steer,
    guardian_review_of,
    guardian_reviews_for,
)
from blank_api.services.agent.session_helpers import (
    DELEGATE_TOOLS,
    _delegated_usage,
    _tokens_spent,
    filter_specs_by_turn_state,
    role_for_node,
    tool_profile,
)
from blank_api.services.agent.reminders import (
    TODO_TURNS_BETWEEN_REMINDERS,
    TODO_TURNS_SINCE_WRITE,
    _turns_since_tool,
    tool_call_args,
    tool_call_name,
    turn_reminders,
)
from blank_api.services.agent.cost import cost_limit, current_pricing, estimate_cost
from blank_api.services.agent.vision_proxy import describe_for_session
from blank_api.services.agent.restart import build_restart_messages, should_restart, summarize_changed
from blank_api.services.agent.verify_hook import (
    check_command,
    failure_note,
    should_check,
)
from blank_api.services.agent.stall import StallBreaker, signature as _stall_signature
from blank_api.services.agent.state import AgentState
from blank_api.services.agent.terminal import cancelled_payload, paused_payload
from blank_api.services.agent import transition as transition_mod
from blank_api.services.agent.directives import READONLY_TOOLS, READ_ONLY, directive_mode
from blank_api.services.agent.intent import (
    ADVISE_INSTRUCTION,
    INTENT_ACT,
    INTENT_ADVISE,
    INTENT_ANSWER,
    INTENT_INSTRUCTION,
    REPORT_INSTRUCTION,
    as_report,
    demands_action,
    derive_answer_fallback,
    guess_intent,
    normalize_answer,
    parse_intent,
    unwrap_goal,
)
from blank_api.services.agent.context import (
    breakdown,
    ContextCompactor,
    build_summary_prompt,
    guardian_trail,
    load_summary_json,
    render_summary,
    replacement_record,
)
from blank_api.services.agent.router import TIER_LABELS, Router
from blank_api.services.agent.notifications import (
    _monitor_span_hint,
    _subagent_settle_note,
    _with_subagent_note,
    authored,
    render_hook_context,
    render_monitor_notifications,
    render_shell_notifications,
    render_subagent_notifications,
    render_subagent_settlement,
    render_workflow_notifications,
)
from blank_api.services.agent.payload import render
from blank_api.services.agent.placeholders import (
    scan_messages as scan_placeholder_messages,
)
from blank_api.services.agent.unknowns import (
    corpus as facts_corpus,
    decide as decide_fact,
    explain as explain_unknowns,
    facts_of_arguments,
    questions_for as questions_for_unknowns,
    unverified,
)
from blank_api.services.agent.usage import account_call, accumulate_usage, merge_usage
from blank_api.services import approval_rules
from blank_api.services import metrics
from blank_api.services import plan_mode
from blank_api.services import shell_tasks
from blank_api.services.features import is_enabled as feature_enabled
from blank_api.services.guardian import Guardian
from blank_api.services.hooks import (
    EXPAND_PAYLOAD_KEYS,
    STOP_HOOK_BLOCK_CAP,
    HookRunner,
    run_expansion_hooks,
    stop_hook_block_cap,
)
from blank_api.services.models.base import ChatMessage, ModelAdapter, ModelError, ModelResponse, Usage
from blank_api.services.models.budget import grown_max_tokens, output_ceiling
from blank_api.services.effort import (
    EffortPolicy,
    ThinkingConfig,
    resolve_turn_effort,
    thinking_budget_ceiling,
    tighten_for_step,
)
from blank_api.services.plan import (
    normalize_goal,
    normalize_steps,
    plan_progress,
)
from blank_api.services.agent.planner import (
    build_plan,
    repair_hint as build_repair_hint,
    revise_plan,
)
from blank_api.services.permissions import (
    ASK,
    MODE_DEFAULT,
    MODE_PLAN,
    READ_ONLY_TOOLS,
    SCOPE_ONCE,
    SCOPE_PREFIX,
    SCOPE_SESSION,
    PermissionPolicy,
    approval_options,
    is_irreversible,
    memo_rule,
    parse_decision,
    render_rule,
    session_grant_category,
    tool_grant_too_wide,
)
from blank_api.services.sandbox.tiers import host_bypass_requested
from blank_api.services.tools.ask import (
    fill_defaults,
    normalize_questions,
    parse_answer_meta,
    render_answers,
    validate_model_arguments,
)
from blank_api.services.tools.goals import (
    goal_decision,
    goal_question,
    normalize_proposal,
    validate_proposal,
    wants_confirmation,
)
from blank_api.services.tools.base import (
    ToolContext,
    ToolDefinition,
    ToolOutcome,
    approval_key,
    validate_arguments,
)
from blank_api.services.tools.gateway import ToolGateway, sandbox_backend_event_field
from blank_api.services.tools.registry import PARALLEL_SAFE_TOOLS
from blank_api.services.tools.skills import (
    activate_from_tool_results,
    render_skill_activation,
)
# 审查最多跑几轮。审查不通过会回到执行，而执行不一定有新东西可改；没有这个上限，
# 一次"审查没给出结论"就能把 审查→执行 的回路跑到预算耗尽。
# 单步思考超过这个量就算"想太久"：实测正常步是 7-1200 token，动手前那几步是
# 2863-16851。取 2000 是为了卡在两者之间——高过正常步，又低于最小的一次长考。
# 同一轮最多催几次。催多了它会开始为"少想"而少想，比想多了更糟。


# 环境缺口推回执行的次数上限。缺一条命令却拿「需要你装」收尾时，执行节点会把它
# 推回一轮并给出补齐顺序；第二次之后仍没有动作就允许如实收尾——断网、没权限这类
# 真装不上也是一种结论，但必须带着试过什么、报错是什么（见 remediation.py）。
# 「只看不动手」推回执行的次数上限。模型把计划当回答交回来（例如读了几眼就说
# 「可以做，需要新建……」）时，执行节点推回一轮要求它直接动手；两次仍不动手
# 就允许收尾，避免把不配合的模型困在空转里。
# 模型返回「既没有正文也没有工具调用」时补的这一句。放在 system 里而不是 user：
# 它不是用户说的话，回放历史时也不该被当成一次人工追问。

# 会改权限模式的工具。它们不写工作区，却改变后续每一次调用的判定，所以成功执行后
# 单独落一条 `permission.mode_changed`：治理快照里看得到模式，但看不到"是谁在何时拨的"。


# 溢出结果的落盘目录。放在 .blank 下：它是运行时证据，不进仓库，也不占交付目录。
# 会改变工作区内容的工具：只有它们成功之后才谈得上"改完校验"。




























def assumption_ledger(events: list) -> list[dict]:
    """从事件流重放「替你定的」账本。

    交付文本产生在另一个进程回合里（用户答完 → resume → 新 session），内存里那本账
    已经不在了。事件流是唯一的跨回合事实来源，所以这里按同一套规则重放一遍。
    """
    ledger: list[dict] = []
    for event in events or []:
        if getattr(event, "type", "") != "question.answered":
            continue
        payload = getattr(event, "payload", None) or {}
        defaulted = [item for item in payload.get("defaulted") or [] if isinstance(item, dict)]
        for item in defaulted:
            key = _assumption_key(item)
            ledger[:] = [entry for entry in ledger if _assumption_key(entry) != key]
            ledger.append(
                {
                    "id": str(item.get("id") or ""),
                    "header": str(item.get("header") or ""),
                    "question": str(item.get("question") or ""),
                    "value": str(item.get("value") or ""),
                }
            )
        defaulted_ids = {str(item.get("id") or "") for item in defaulted}
        for qid in payload.get("answered_ids") or []:
            if str(qid) in defaulted_ids:
                continue
            ledger[:] = [entry for entry in ledger if str(entry.get("id")) != str(qid)]
    return ledger


def _with_delivery_notes(
    text: str,
    session: "AgentSession",
    state: dict | None = None,
    *,
    assumptions: list[dict] | None = None,
) -> str:
    """交付正文末尾补一句「替你定的」——真发生过才加，没发生一个字都不加。"""
    ledger = assumptions if assumptions is not None else getattr(session, "assumptions", None)
    rows = [
        f"· {item.get('header')}：{item.get('value')}" if item.get("header") else f"· {item.get('value')}"
        for item in (ledger or [])
        if str(item.get("value") or "").strip()
    ]
    if not rows:
        return text
    note = "替你定的（用户没答，按推荐默认值继续）：\n" + "\n".join(rows)
    return f"{text}\n\n{note}" if text else note












# 写/改并行只认「不同文件 + 完全访问档」：同文件会撞备份与读后写状态，
# 默认档/接受编辑档可能弹审批，并行 gather 没法按顺序等同一张卡。










# 只推测这三类：没有副作用、结果与参数一一对应、重复执行也不会改变世界。
