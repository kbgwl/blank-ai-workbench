"""v6 §4.7：完全访问档的决策矩阵。

这张表锁住三件事：

1. 工作区内的普通动作（读、写、改、跑命令、测试、装依赖）不再逐条问；
2. 删除 / git push / 部署 / 数据库迁移 / 不可逆命令仍然逐条问；
3. 工作区外写/删仍走独立的 ``scope:outside_write``，不会被 bypass 吞掉。

装依赖只对“纯装依赖”自动放行；复合命令里夹着 gated 动作时必须落回审批。
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from blank_api.services.authorization import authorize
from blank_api.services.permissions import ALLOW, ASK, DENY, MODE_BYPASS, PermissionPolicy
from blank_api.services.safety import SafetyPolicy
from blank_api.services.tools.base import ToolDefinition, ok
from blank_api.services.tools.gateway import ToolGateway

from tests.test_agent_v04 import create_project, create_task, env  # noqa: F401  (夹具)


class _Tool:
    def __init__(self, name: str, risk: str = "medium") -> None:
        self.name = name
        self._risk = risk

    def resolve_risk(self, arguments: dict) -> str:
        return self._risk


def _decide(
    name: str = "run_shell",
    arguments: dict | None = None,
    risk: str = "medium",
    **policy_kwargs,
):
    policy = PermissionPolicy(
        mode=MODE_BYPASS,
        automation_mode="autonomous",
        **policy_kwargs,
    )
    return policy.decide(_Tool(name, risk), arguments or {})


def _safety(**overrides) -> SafetyPolicy:
    values = {
        "shell_enabled": True,
        "network_enabled": False,
        "confirm_all_commands": False,
        "restrict_to_workspace": True,
        "timeout_seconds": 120.0,
    }
    values.update(overrides)
    return SafetyPolicy(**values)


@pytest.mark.parametrize(
    ("name", "arguments", "risk"),
    [
        ("read_file", {"path": "src/a.py"}, "low"),
        ("write_file", {"path": "src/a.py", "content": "x"}, "medium"),
        ("edit_file", {"path": "src/a.py", "old": "a", "new": "b"}, "medium"),
        ("apply_patch", {"path": "src/a.py", "patch": "--- a\n+++ b\n"}, "medium"),
        ("run_shell", {"command": "pytest -q"}, "medium"),
        ("run_tests", {}, "medium"),
        ("run_shell", {"command": "git status"}, "high"),
        ("run_shell", {"command": "git commit -m x"}, "high"),
        ("run_shell", {"command": "pip install requests"}, "high"),
        ("run_shell", {"command": "npm install"}, "high"),
        ("run_shell", {"command": "pnpm add vite"}, "high"),
        ("run_shell", {"command": "curl https://example.com"}, "high"),
    ],
)
def test_bypass_allows_work_inside_the_workspace_without_asking(name, arguments, risk):
    decision = _decide(name, arguments, risk)
    assert decision.outcome == ALLOW
    assert decision.rule == "mode:bypass"


def test_bypass_keeps_delete_push_deploy_and_migration_gated():
    for command in (
        "rm -rf build",
        "git push origin main",
        "npm run deploy",
        "alembic migrate",
        "DROP TABLE users",
    ):
        decision = _decide("run_shell", {"command": command}, "high")
        assert decision.outcome == ASK, command
        assert decision.rule == "v165:high_risk", command


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin main",
        "git reset --hard",
        "git clean -f",
        "rm -rf /",
        "mkfs.ext4 /dev/sda1",
        "shutdown /s",
    ],
)
def test_bypass_never_auto_runs_an_irreversible_command(command):
    decision = _decide("run_shell", {"command": command}, "high")
    assert decision.outcome == ASK
    assert decision.rule == "irreversible"


def test_bypass_cannot_swallow_a_builtin_deny(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    verdict = _safety().gate("run_shell", {"command": "format C:"}, workspace, mode="bypass")
    assert verdict.denied
    assert verdict.rule == "builtin:destructive"


def test_bypass_outside_write_stays_an_independent_approval(tmp_path):
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (outside / "src.txt").write_text("x", encoding="utf-8")
    context = SimpleNamespace(
        root=str(workspace),
        safety=_safety(),
        permissions=PermissionPolicy(mode=MODE_BYPASS, automation_mode="autonomous"),
    )

    read = authorize(_Tool("run_shell", "high"), {"command": f'dir "{outside}"'}, context)
    assert read.outcome == ALLOW

    write = authorize(
        _Tool("run_shell", "high"),
        {"command": f'copy "{outside / "src.txt"}" "{outside / "dst.txt"}"'},
        context,
    )
    assert write.outcome == ASK
    assert write.rule == "scope:outside_write"
    assert write.resources


def test_bypass_respects_a_matrix_deny():
    decision = _decide("run_shell", {"command": "pip install requests"}, "high", automation_allowed=False)
    assert decision.outcome == DENY
    assert decision.rule == "v165:action_denied"


async def test_bypass_gateway_runs_twenty_mixed_calls_without_approval(env, workspace):
    """v6 §4.6 D：连续 20 次普通工具调用不得产生一张审批卡。

    这里走真实的 ToolGateway.authorize 路径（权限 + 安全 + 资源），只把工具
    处理器换成不落盘的探针，避免把单测变成一次 shell 集成测试。
    """
    project_id = await create_project(env, workspace)
    task_id = await create_task(env, project_id, ["连续二十次普通调用"])

    async def handler(context, arguments):  # pragma: no cover - 只验证网关判定
        return ok("done")

    gateway = ToolGateway(
        [
            ToolDefinition(
                name="run_shell",
                description="d",
                input_schema={"type": "object", "required": ["command"]},
                risk_level="high",
                handler=handler,
            )
        ]
    )
    context = replace(
        env.context(task_id, workspace),
        permissions=PermissionPolicy(mode=MODE_BYPASS, automation_mode="autonomous"),
    )
    commands = [
        "pytest -q",
        "pip install requests",
        "git status",
        "npm install",
        "git commit -m probe",
    ] * 4

    for command in commands:
        result = await gateway.execute("run_shell", {"command": command}, context, "execute_action")
        assert result["ok"] is True, (command, result)
        assert result.get("status") != "awaiting_approval", (command, result)

