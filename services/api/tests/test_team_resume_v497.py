"""ARCH-07b：团队轮重启扫描不能判死「有在途 AgentRun」的轮次。"""

from __future__ import annotations

import uuid

import pytest

from tests.test_agent_v04 import env  # noqa: F401
from tests.test_team import _isolate_team_engine, make_group  # noqa: F401

from blank_api.db import get_session_factory
from blank_api.models.run import AgentRun
from blank_api.models.task import Task
from blank_api.models.team import TeamMessage, TeamRound
from blank_api.services.team import recover_interrupted_rounds

pytestmark = pytest.mark.usefixtures("_isolate_team_engine")


async def _orphan_round(env, workspace, *, with_run: bool):  # noqa: F811
    project_id, provider_id, group_id = await make_group(env, workspace)
    async with get_session_factory()() as session:
        task = Task(
            id=str(uuid.uuid4()),
            project_id=project_id,
            provider_id=provider_id,
            title="团队轮",
            goal="说一句话",
            status="running",
            acceptance_criteria=[],
            acceptance_results=[],
            attachments=[],
            max_steps=8,
        )
        session.add(task)
        await session.flush()
        round_row = TeamRound(
            id=str(uuid.uuid4()),
            group_id=group_id,
            status="running",
            queue=[],
            spoken=[],
        )
        session.add(round_row)
        await session.flush()
        message = TeamMessage(
            group_id=group_id,
            round_id=round_row.id,
            role="bot",
            bot_name="后端",
            status="running",
            task_id=task.id,
        )
        session.add(message)
        await session.flush()
        if with_run:
            session.add(
                AgentRun(
                    id=str(uuid.uuid4()),
                    task_id=task.id,
                    status="running",
                    request_payload={
                        "origin": "team",
                        "team": {
                            "group_id": group_id,
                            "round_id": round_row.id,
                            "message_id": message.id,
                            "bot_id": "",
                        },
                    },
                )
            )
        await session.commit()
        return round_row.id, message.id


async def test_round_with_active_run_survives_restart(env, workspace):
    round_id, message_id = await _orphan_round(env, workspace, with_run=True)

    assert await recover_interrupted_rounds() == 0

    async with get_session_factory()() as session:
        round_row = await session.get(TeamRound, round_id)
        message = await session.get(TeamMessage, message_id)
        assert round_row is not None and round_row.status == "running"
        assert message is not None and message.status == "running"


async def test_orphan_round_is_still_interrupted(env, workspace):
    round_id, message_id = await _orphan_round(env, workspace, with_run=False)

    assert await recover_interrupted_rounds() == 1

    async with get_session_factory()() as session:
        round_row = await session.get(TeamRound, round_id)
        message = await session.get(TeamMessage, message_id)
        assert round_row is not None and round_row.status == "failed"
        assert message is not None and message.status == "failed"
