"""Standalone run worker: ``python -m blank_api.worker``.

HTTP 入口只负责把 run 写进 ``agent_runs``（``BLANK_INPROCESS_RUNNER=0`` 时连进程内
执行也关掉），这个进程负责认领与执行。数据库是唯一的真源：进程随时可以被杀掉，
下次启动继续从 queued / 租约过期的行往下领；已经写进 ``tool.completed`` 执行日志的
工具结果不会重跑（检查点只到节点边界，粒度不够——见 docs/REA-WAVE4-CODEX-RUNTIME §7.56）。

环境变量：
    BLANK_WORKER_ONCE=1            扫一轮就退出（探针/一次性排空）
    BLANK_WORKER_POLL_SECONDS      空闲轮询间隔，默认 2 秒
    BLANK_WORKER_LEASE_SECONDS     认领租约，默认 90 秒；心跳取 min(30 秒, 租约/3)
    BLANK_WORKER_CONCURRENCY       同时执行的 run 数，默认 2
    BLANK_WORKER_ID                固定 worker 身份（默认 主机名-随机串）
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from datetime import datetime, timedelta

from sqlalchemy import or_, select

from blank_api.api.routes import tasks as task_routes
from blank_api.db import get_session_factory
from blank_api.models.run import AgentRun
from blank_api.models.task import Task
from blank_api.models.trigger import AgentTrigger
from blank_api.schemas.task import TaskRunIn
from blank_api.services import metrics
from blank_api.services.agent import triggers as triggers_module
from blank_api.services.agent import watchdog as watchdog_module
from blank_api.services.agent.events import EventRecorder
from blank_api.services.agent.terminal import terminal_detail
from blank_api.services.agent.queue import abandon_run, claim_run, finish_run, utc_now
from blank_api.services.features import is_enabled

log = logging.getLogger("blank_api.worker")

POLL_SECONDS = float(os.environ.get("BLANK_WORKER_POLL_SECONDS") or 2)
LEASE_SECONDS = int(os.environ.get("BLANK_WORKER_LEASE_SECONDS") or 90)


def _concurrency() -> int:
    try:
        return max(1, int(os.environ.get("BLANK_WORKER_CONCURRENCY") or 2))
    except ValueError:
        return 2


CONCURRENCY = _concurrency()
ONCE = (os.environ.get("BLANK_WORKER_ONCE") or "0").strip().lower() in ("1", "true", "yes", "on")


def worker_id() -> str:
    configured = (os.environ.get("BLANK_WORKER_ID") or "").strip()
    if configured:
        return configured
    return f"{socket.gethostname() or 'worker'}-{uuid.uuid4().hex[:8]}"


async def _candidates() -> list[tuple[str, str, int]]:
    """(run_id, task_id, attempts)：此刻可以被认领的行。"""
    now = utc_now()
    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                select(AgentRun.id, AgentRun.task_id, AgentRun.attempts)
                .where(
                    or_(
                        AgentRun.status == "queued",
                        (AgentRun.status == "running")
                        & (
                            (AgentRun.lease_expires_at.is_(None))
                            # 与 claim_run 同一条边界：等于 now 就算过期，否则这一拍扫不到它
                            | (AgentRun.lease_expires_at <= now)
                        ),
                    )
                )
                .order_by(AgentRun.created_at, AgentRun.id)
            )
        ).all()
    return [(row[0], row[1], int(row[2] or 0)) for row in rows]


async def _give_up(run_id: str, task_id: str, message: str) -> bool:
    """判死一条不再重试的 run，并把原因写进任务状态。"""
    async with get_session_factory()() as session:
        if not await abandon_run(session, run_id):
            # 租约还新鲜：另一个进程正在跑，不能替它判死
            log.warning("跳过判死：run=%s 仍被现役 worker 持有", run_id)
            return False
    await task_routes._record_run_failure(task_id, run_id, RuntimeError(message))
    return True


async def _fail_claimed(run_id: str, task_id: str, worker: str, message: str) -> None:
    """认领之后才发现跑不了：以 owner 身份写 failed，否则租约还新鲜、abandon 判不了死。"""
    async with get_session_factory()() as session:
        await finish_run(session, run_id, "failed", worker)
    await task_routes._record_run_failure(task_id, run_id, RuntimeError(message))


async def _request_for(run_id: str):
    """从 run 的入参快照重建 RunRequest；和启动恢复走同一个构造函数。"""
    async with get_session_factory()() as session:
        run = await session.get(AgentRun, run_id)
        if run is None:
            return None
        task = await session.get(Task, run.task_id)
        if task is None:
            return None
        raw_payload = dict(run.request_payload or {})
        if str(raw_payload.get("origin") or "") == "team":
            request = await task_routes._team_run_request(raw_payload, task)
            request.run_id = request.run_id or run.id
            return request
        resume_decision = raw_payload.get("resume_decision")
        try:
            payload = TaskRunIn.model_validate(raw_payload)
        except Exception:
            return None
        request = await task_routes._run_request(
            session,
            task,
            payload,
            None,
            # 审批恢复的内部载荷：重建不出来就等于普通 run，绝不能按崩溃续跑
            # 把用户刚点的决定悄悄丢掉。
            resume_decision=(
                resume_decision if isinstance(resume_decision, dict) else None
            ),
        )
        request.run_id = run_id
        return request


async def expire_stale_approvals() -> int:
    """把「审批已过期、也没人再来点」的任务收敛成失败。

    审批卡有有效期（默认 24 小时，``BLANK_APPROVAL_TTL_SECONDS`` 可调）。过期之后
    那张卡再也批不动——提交会拿到 409。但任务状态原先一直停在 ``waiting_approval``：
    界面写着「进行中」，用户既批不了、也没有重试入口，只能关掉重开一轮。真实 GUI
    验收里这个死状态连撞三次（两次是我离开工位超过 5 分钟，一次是点了才被告知过期）。

    收敛成 failed 而不是悄悄删除：界面因此给出「重试」，用户知道发生了什么。
    留一条 ``approval.expired`` 事件说明原因，事后能追。

    **不看 ``background_execution``。** 那个 flag 的语义是「让 Agent 自己发起一轮」，
    而这里做的是状态维护：一张已经批不动的卡必须有人收尾，否则任务永远停在
    waiting_approval，界面上既批不了也没有重试入口。它默认关闭，于是这条收敛
    在真机上从未执行过——本次 GUI 验收里那张卡挂了 44 分钟，就是被这行挡住的。
    同类先例：``tasks.py:1392``、``channels/inbound.py:167`` 都刻意绕过这个 flag。
    """
    from blank_api.services.agent.graph import approval_ttl_seconds

    cutoff = utc_now() - timedelta(seconds=approval_ttl_seconds() + 60)
    expired: list[str] = []
    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                select(Task.id).where(
                    Task.status == "waiting_approval",
                    Task.updated_at <= cutoff,
                )
            )
        ).scalars().all()
        for task_id in rows:
            task = await session.get(Task, task_id)
            if task is None or task.status != "waiting_approval":
                continue
            task.status = "failed"
            task.failure_reason = (
                "审批已过期：这张审批卡超过有效期没人处理，本轮已结束。需要继续请点「重试」。"
            )
            task.updated_at = utc_now()
            expired.append(task_id)
        if expired:
            await session.commit()
    for task_id in expired:
        try:
            recorder = EventRecorder(get_session_factory(), task_id)
            await recorder.add(
                "approval.expired",
                "worker",
                {"reason": "审批卡超过有效期没人处理，任务已收敛为失败，可重试"},
            )
            # 终态码与运行时收尾走同一个纯函数：这是唯一绕开 ``runtime._finish``
            # 的终态路径，两条路各写一份结构，界面就得认两种形状。
            await recorder.add(
                "task.failed",
                "worker",
                {
                    "status": "failed",
                    "reason": "approval_expired",
                    "terminal": terminal_detail("failed", "approval_expired", {}),
                },
            )
        except Exception:
            log.exception("记录审批过期事件失败 task=%s", task_id)
    if expired:
        log.warning("审批过期收敛 %d 条任务：%s", len(expired), ",".join(t[:8] for t in expired))
    return len(expired)


async def _run_candidate(
    run_id: str,
    task_id: str,
    attempts: int,
    worker: str,
    attempt_limit: int,
) -> bool:
    """认领并执行一条候选；返回是否真的被本进程领走。

    失败/重建入参失败的 run 只要认领成功就算 handled：下一拍能不能重试由
    attempts 与租约决定，不能因为这一次执行没跑完就把它当成没发生过。
    """
    if attempts >= attempt_limit:
        metrics.inc(metrics.WORKER_ABANDONED)
        await _give_up(
            run_id,
            task_id,
            f"这条任务连续 {attempts} 次没能正常启动（上一次执行没有正常收尾），"
            "已停止自动重试。请点「重试」重新发起。",
        )
        return False
    if not await _claim(run_id, worker):
        return False
    crashed = attempts > 0
    # v0.10.1 §2：独立 worker 的开跑事件与进程内 runner 同名同义，
    # 「排队了但没人跑」和「跑起来后失败」在事件流里必须可区分。
    try:
        await EventRecorder(get_session_factory(), task_id).add(
            "run.started",
            "worker",
            {"run_id": run_id, "worker_id": worker, "crashed": crashed},
        )
    except Exception:
        log.warning("记录 run.started 失败 run=%s", run_id, exc_info=True)
    if crashed:
        # 上一次认领后没写终态（进程被杀/断电）。这个数就是"崩溃恢复真的发生过几次"，
        # 没有它，"我们从崩溃里恢复得怎么样"只能靠日志翻。
        metrics.inc(metrics.WORKER_RECOVERED)
    try:
        request = await _request_for(run_id)
    except Exception as error:
        log.exception("重建执行入参失败 run=%s", run_id)
        await _fail_claimed(run_id, task_id, worker, f"无法恢复执行入参：{error}")
        return True
    if request is None:
        await _fail_claimed(run_id, task_id, worker, "任务或运行记录已不存在，无法继续执行")
        return True
    try:
        await task_routes._execute_claimed_run(
            run_id,
            worker,
            request,
            crashed=crashed,
            lease_seconds=LEASE_SECONDS,
        )
        if request.team_scope:
            try:
                from blank_api.services.team import finalize_recovered_team_turn

                await finalize_recovered_team_turn(run_id)
            except Exception:
                log.exception("团队轮恢复收尾失败 run=%s", run_id)
    except asyncio.CancelledError:
        # 进程被要求停下：租约留给下一个进程接管
        raise
    except Exception:
        # _execute_claimed_run 自己会写 task.failed；这里只保证不把整轮循环带走
        log.exception("执行失败 run=%s", run_id)
    metrics.inc(metrics.WORKER_RUN_FINISHED)
    return True


async def run_once(worker: str | None = None) -> int:
    """扫一轮队列，返回这一轮真正被本进程领走的 run 数量。

    同一轮最多 ``BLANK_WORKER_CONCURRENCY`` 条并发执行；一条长任务不再把整条
    队列堵死。每条 run 的认领、事件、执行仍是同一套函数，并发只改变调度。
    """
    worker = worker or worker_id()
    # 审批过期收敛（v163 验收补）：先清掉再也走不下去的等待，别让它一直挂着"进行中"。
    try:
        await expire_stale_approvals()
    except Exception:
        log.exception("审批过期收敛失败（不影响本轮认领）")
    # 先放到点的触发器（v162）：它们会产生新的 queued run，紧接着的那一轮扫描
    # 就能认领，不必等下一次轮询。开关关着时这一步什么都不做。
    # start_runner=False：这一轮马上就要认领，放行时再起一个执行者就是两个人在抢。
    await release_due_triggers(start_runner=False)
    # 巡检（v162）：只看已存在的 run，不改状态。放在认领之前，这样"刚刚到期"的
    # 租约能先被记一笔诊断，而不是被下一轮认领之后再也看不到。
    await inspect_runs()
    attempt_limit = task_routes.recovery_attempt_limit()
    candidates = await _candidates()
    if not candidates:
        return 0
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def guarded(run_id: str, task_id: str, attempts: int) -> bool:
        async with semaphore:
            try:
                return await _run_candidate(run_id, task_id, attempts, worker, attempt_limit)
            except asyncio.CancelledError:
                raise
            except Exception:
                # 一条候选的意外异常不能把同一轮的其他 run 一起带走；
                # 下一拍仍会按租约/attempts 重新判定它。
                log.exception("处理候选 run 失败 run=%s", run_id)
                return False

    results = await asyncio.gather(
        *(guarded(run_id, task_id, attempts) for run_id, task_id, attempts in candidates)
    )
    return sum(1 for item in results if item)


async def _task_for_trigger(session, row: AgentTrigger, body: dict) -> Task | None:
    """定时触发在第一次到点时才建任务：prompt 就是这条任务的 goal。

    提前建会在任务列表里多出一条从没跑过的草稿；到点再建，用户看到的第一条
    记录就是真的跑过的那次。建完把 id 写回触发器，后续每一跳沿用同一条任务
    （Claude 的 cron prompt 也是在同一个会话里续着跑，不是每次开新会话）。
    """
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return None
    from blank_api.api.routes.tasks import persist_task
    from blank_api.schemas.task import TaskCreate

    title = prompt.splitlines()[0].strip() or prompt
    created = await persist_task(
        session,
        row.project_id,
        TaskCreate(
            title=title[:200],
            goal=prompt,
            scenario=body.get("scenario") or "",
            provider_id=row.provider_id or None,
        ),
    )
    row.task_id = created.id
    return created


async def release_one(trigger_id: str, *, start_runner: bool = False) -> bool:
    """放行一条触发器。返回是否真的入队。

    抽出来是为了让 IM 入站能复用完全相同的入队动作：那条路是"人发了一句话"，
    不该受 ``background_execution`` 这个**后台自主**闸门约束（默认关着，
    关着时客户配好通道发消息会一直没反应）。执行路径仍然只有这一条。
    """
    from blank_api.services.agent import cron as cron_module

    async with get_session_factory()() as session:
        row = await session.get(AgentTrigger, trigger_id)
        if row is None or row.status != triggers_module.STATUS_PENDING:
            return False
        body = dict(row.payload or {})
        kind = body.get("kind")
        task = await session.get(Task, row.task_id) if row.task_id else None
        if task is None and kind in (cron_module.KIND_CRON, cron_module.KIND_WAKEUP):
            task = await _task_for_trigger(session, row, body)
        if task is None:
            row.status = triggers_module.STATUS_SKIPPED
            row.payload = {**body, "error": "关联任务不存在"}
            await session.commit()
            return False
        if task.status in ("running", "queued"):
            if kind in (cron_module.KIND_CRON, cron_module.KIND_WAKEUP):
                # 定时/唤醒绑定的任务还在跑：顺延一会儿再看，而不是把这次触发吞掉。
                # 直接标记 fired 会让「设了提醒却不响」，比晚一分钟糟得多。
                row.fire_at = utc_now() + timedelta(seconds=cron_module.BUSY_DEFER_SECONDS)
                await session.commit()
                return False
            # 已经有人在跑：标记成已放行即可，不重复入队。
            await triggers_module.mark_fired(session, row)
            await session.commit()
            return False
        payload = TaskRunIn.model_validate(row.run_payload or {})
        await task_routes.launch_task(
            session, task, payload, None, start_runner=start_runner
        )
        await triggers_module.mark_fired(session, row)
        await _reschedule_repeat(session, row)
        await session.commit()
        return True


async def _reschedule_repeat(session, row: AgentTrigger) -> str:
    """重复任务（每天/每周/cron）放行后登记下一次。返回新触发器 id，没登记返回空串。

    重复不是"一条记录反复放行"：那条行已经是 fired，改回 pending 会让
    「第几次」变得不可考，而且两次执行之间会共用同一个 fired_at。所以新登记
    一条，dedupe_key 带上下次到点时间——既不会和旧的撞唯一约束，也能一眼看出
    这是排给哪个时刻的。
    """
    from blank_api.services.agent import cron as cron_module
    from blank_api.services.agent import schedule as schedule_module

    body = dict(row.payload or {})
    repeat = body.get("repeat") or {}
    if not isinstance(repeat, dict) or not repeat:
        return ""
    if row.fire_at is None:
        return ""

    if str(repeat.get("kind") or "") == cron_module.KIND_CRON:
        try:
            spec = cron_module.parse(str(repeat.get("expr") or body.get("cron") or ""))
        except cron_module.CronError as error:
            row.payload = {**body, "repeat_error": str(error)}
            return ""
        offset = cron_module.local_offset()
        next_at = cron_module.next_local(spec, row.fire_at + offset) - offset
        job_id = str(body.get("job_id") or row.dedupe_key)
        next_at = cron_module.jittered(
            next_at, job_id=job_id, recurring=True, spec=spec, offset=offset
        )
        # 重复任务 7 天后自动结束：期限钉在 payload.ends_at（排定那一刻算，
        # 不跟着每次重排往后滚）。老数据没有 ends_at 时退回行上的 expires_at。
        deadline = row.expires_at
        raw_deadline = body.get("ends_at")
        if raw_deadline:
            try:
                deadline = datetime.fromisoformat(str(raw_deadline))
            except ValueError:
                deadline = row.expires_at
        if deadline is not None and next_at > deadline:
            return ""
        event = triggers_module.normalize(
            event_type=row.event_type,
            source=row.source,
            payload=body,
            dedupe_key=f"{job_id}:{next_at.strftime('%Y%m%d%H%M')}",
            expires_at=next_at + cron_module.RECURRING_LIFETIME + cron_module.EXPIRY_GRACE,
        )
    else:
        next_at = schedule_module.next_fire(row.fire_at, repeat)
        if next_at is None:
            # 读不懂的重复说明：停止再登记，别按错误周期狂刷。
            row.payload = {**body, "repeat_error": "重复说明读不懂，已停止排下一次"}
            return ""
        event = triggers_module.normalize(
            event_type=row.event_type,
            source=row.source,
            payload=body,
            dedupe_key=f"{row.dedupe_key}:{next_at.strftime('%Y%m%d%H%M')}",
            # 窗口要盖住到点那一刻：默认 24 小时窗口对"每天"刚好卡在边界上，
            # 「每周」更是必然过期。这里给到点后一周。
            expires_at=next_at + timedelta(days=7),
        )
    fresh, _ = await triggers_module.ingest(
        session,
        row.project_id,
        event,
        task_id=row.task_id,
        provider_id=row.provider_id,
        run_payload=row.run_payload,
        fire_at=next_at,
    )
    return fresh.id


async def discard_session_scoped_jobs() -> int:
    """进程启动时作废「只活在本会话」的定时任务。

    Claude 的 ``durable=false`` 只活在当前 REPL 会话里；``ScheduleWakeup`` 更是
    会话内循环的一部分，进程没了循环也就断了。本地没有"会话"这层对象，用
    "API 进程启动"近似：启动时把 pending 的非持久 cron 与唤醒一律取消。

    持久任务（durable=true，落在库里等价于 ``.claude/scheduled_tasks.json``）
    不动；它们跨重启保留，由 ``due()`` 在到点后补跑一次。

    只碰 agent 自己排的 schedule 事件（payload 里带 kind），别的触发器一概不动。
    """
    from blank_api.services.agent import cron as cron_module

    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                select(AgentTrigger)
                .where(AgentTrigger.event_type == triggers_module.EVENT_SCHEDULE)
                .where(AgentTrigger.status == triggers_module.STATUS_PENDING)
            )
        ).scalars().all()
        dropped = 0
        for row in rows:
            body = dict(row.payload or {})
            kind = body.get("kind")
            if kind == cron_module.KIND_WAKEUP or (
                kind == cron_module.KIND_CRON and not body.get("durable")
            ):
                row.status = triggers_module.STATUS_CANCELLED
                row.payload = {**body, "cancelled_reason": "session_restart"}
                dropped += 1
        await session.commit()
    if dropped:
        log.info("启动清理：作废 %d 条会话内定时任务", dropped)
    return dropped


async def release_due_triggers(*, start_runner: bool | None = None) -> int:
    """把到点的触发器推进 run 队列（v162 §5 的本地定时器）。

    只入队、不在这里执行：执行路径必须只有一条（worker 的认领循环），否则
    "谁在跑这条任务"会出现两个答案，而租约只能挡住其中一个。

    ``start_runner`` 的决定权在调用方：
    * ``run_once``（独立 worker 进程）传 False——它自己马上就会认领，这里再起一个
      就是两个执行者抢同一条 run；
    * ``supervise_once``（桌面形态）不传——按 ``BLANK_INPROCESS_RUNNER`` 判断，
      桌面默认没有第二个进程来认领，放行时必须自己起跑。

    失败一条不影响其他条：触发器是个别事件，一条跑不起来不该让整轮扫描停下。

    这里**不看 ``background_execution``**：那条 flag 管的是「后台自己发起的事」，
    而到点该跑的触发器是人明确交代过的（「9 点提醒我」）。被一个默认关闭的 BETA
    开关挡住，表现就是「设了提醒永远不响」——比不提供这个功能更糟。
    """
    # 局部导入：routes.tasks 反向依赖 worker（放行要复用 launch_task），模块级会成环。
    from blank_api.api.routes.tasks import inprocess_runner_enabled

    run_now = inprocess_runner_enabled() if start_runner is None else bool(start_runner)
    released = 0
    async with get_session_factory()() as session:
        await triggers_module.expire_stale(session)
        await session.commit()
        rows = await triggers_module.due(session)
        trigger_ids = [row.id for row in rows]
    for trigger_id in trigger_ids:
        try:
            # 桌面形态只有 API 进程在跑（没有独立 worker 认领队列）。这里若不入队即起跑，
            # "到点"只会把任务变成一条永远 queued 的记录——界面上一直在等，实际没人动。
            # 执行路径仍然只有 launch_task 一条，只是不再依赖外部轮询。
            if await release_one(trigger_id, start_runner=run_now):
                released += 1
        except Exception as error:  # noqa: BLE001 - 单条失败不该带走整轮
            log.warning("触发器放行失败 trigger=%s: %s", trigger_id, error)
    return released


async def supervise_once() -> dict[str, int]:
    """v165 Phase 3：API 进程内的一轮后台巡检，返回各条动作的真实条数。

    桌面形态默认只有 API 进程在跑（``BLANK_INPROCESS_RUNNER=1``），而
    ``release_due_triggers`` / ``inspect_runs`` / ``expire_stale_approvals``
    原先只挂在独立 worker 的 ``run_once()`` 里——于是「关窗后触发器照样到点」
    「卡死任务被 Watchdog 记一笔」在真机上根本没执行。这里补上唯一缺口，
    不新造状态机：三件事都复用既有函数，队列仍只有一条执行路径。

    每一项单独 try：巡检是旁路人，一件坏掉不该让另外两件停摆。
    """
    result = {"triggers": 0, "watch": 0, "alerts": 0, "expired_approvals": 0}
    # watch 扫描要在同一拍里跑：它和「到点」是同一件事的两种唤醒方式（时间 / 变化），
    # 分开两次巡检会让"盯着"最多晚一拍才反应。
    from blank_api.services.agent.watch_scan import watch_once

    for key, action in (
        ("triggers", release_due_triggers),
        ("watch", watch_once),
        ("alerts", inspect_runs),
        ("expired_approvals", expire_stale_approvals),
    ):
        try:
            result[key] = int(await action())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 单项巡检失败不影响其余两项
            log.warning("后台巡检 %s 失败", key, exc_info=True)
    return result


async def inspect_runs() -> int:
    """Watchdog 一轮巡检（v162，开关 watchdog）。返回这一轮新记下的告警条数。

    刻意不在巡检里改 run 状态：判死与放行都由正常的认领路径负责。观察者一旦
    动手改状态，出问题时就没有第三方能回答"当时它看到的是什么"。
    """
    if not is_enabled("watchdog"):
        return 0
    try:
        async with get_session_factory()() as session:
            alerts = await watchdog_module.sweep(session)
        return len(alerts)
    except Exception:  # noqa: BLE001 - 巡检失败绝不能带走 worker 主循环
        log.warning("Watchdog 巡检失败", exc_info=True)
        return 0


async def _claim(run_id: str, worker: str) -> bool:
    async with get_session_factory()() as session:
        return await claim_run(session, run_id, worker, lease_seconds=LEASE_SECONDS)


async def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    worker = worker_id()
    log.info(
        "worker %s 启动：poll=%.1fs lease=%ss once=%s",
        worker,
        POLL_SECONDS,
        LEASE_SECONDS,
        ONCE,
    )
    # CPU 限速探针要跑两轮真自旋（约 3 秒）。放在认领之前、线程里做完：
    # 首个 run 的租约只有几秒，让探针在事件循环里同步跑会把心跳饿死。
    try:
        from blank_api.services.sandbox import boundary

        await asyncio.to_thread(boundary.measure)
    except Exception:  # noqa: BLE001 - 探测失败只影响记账，不该挡住认领
        log.warning("沙箱边界预热失败（不影响认领）", exc_info=True)
    # 审批决定已落账、恢复却没入队的任务，启动时补一次；只入队，执行仍由下面
    # 唯一的认领循环负责。
    try:
        await task_routes.recover_orphan_approvals(start_runner=False)
    except Exception:  # noqa: BLE001 - 补偿失败不该挡住 worker 启动
        log.warning("审批恢复补偿失败（不影响认领）", exc_info=True)
    while True:
        try:
            handled = await run_once(worker)
        except asyncio.CancelledError:
            raise
        except Exception:
            # 数据库短暂不可用不该让 worker 进程退出，下一轮再试
            log.exception("扫描队列失败")
            handled = 0
        if ONCE:
            return 0
        if handled:
            continue
        await asyncio.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(0)
