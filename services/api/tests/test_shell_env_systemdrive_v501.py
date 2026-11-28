"""ARCH-08d：子进程环境保留 SystemDrive/WINDIR，避免字面路径落盘。"""

from __future__ import annotations

from blank_api.services.shell_env import (
    POLICY_MINIMAL,
    POLICY_STRICT,
    filter_env,
)


def test_system_drive_and_windir_survive_both_policies() -> None:
    env = {
        "PATH": "C:\\Windows",
        "SYSTEMROOT": "C:\\Windows",
        "SYSTEMDRIVE": "C:",
        "WINDIR": "C:\\Windows",
        "API_KEY": "sk-should-not-pass",
    }
    for policy in (POLICY_MINIMAL, POLICY_STRICT):
        kept = filter_env(env, policy=policy)
        assert kept.get("SYSTEMDRIVE") == "C:", policy
        assert kept.get("WINDIR") == "C:\\Windows", policy
        assert "API_KEY" not in kept, policy
