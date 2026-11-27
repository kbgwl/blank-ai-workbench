"""ARCH-03b：同步 `/run` 可按部署停用，异步入口保持可用。"""

from __future__ import annotations

from tests.test_agent_v04 import (  # noqa: F401
    API,
    create_project,
    create_provider,
    create_task,
    env,
)

from blank_api.api.routes.tasks import run_endpoint_retired


def test_retire_flag_reads_env(monkeypatch) -> None:
    monkeypatch.delenv("BLANK_RUN_ENDPOINT_RETIRED", raising=False)
    assert run_endpoint_retired() is False
    for value in ("1", "true", "yes", "on"):
        monkeypatch.setenv("BLANK_RUN_ENDPOINT_RETIRED", value)
        assert run_endpoint_retired() is True
    monkeypatch.setenv("BLANK_RUN_ENDPOINT_RETIRED", "0")
    assert run_endpoint_retired() is False


async def test_retired_run_route_rejects_before_creating_a_run(env, workspace, monkeypatch):
    project_id = await create_project(env, workspace)
    provider_id = await create_provider(env)
    task_id = await create_task(env, project_id, ["读一眼即可"])

    monkeypatch.setenv("BLANK_RUN_ENDPOINT_RETIRED", "1")
    resp = await env.client.post(
        f"{API}/tasks/{task_id}/run", json={"provider_id": provider_id}
    )
    assert resp.status_code == 410, resp.text
    assert (resp.json().get("error") or {}).get("code") == "run_endpoint_retired"

    # 异步入口不受影响：入队成功，等 worker/进程内 runner 执行。
    monkeypatch.setenv("BLANK_INPROCESS_RUNNER", "0")
    started = await env.client.post(
        f"{API}/tasks/{task_id}/start", json={"provider_id": provider_id}
    )
    assert started.status_code == 202, started.text
    assert started.json()["status"] == "queued"
