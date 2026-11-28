"""Shell snapshot and environment policy.

Claude Code records a shell snapshot per thread so that a later command runs in
the same environment the model *saw* when it planned the command — same cwd,
same PATH, same virtualenv. Without it the model reads `python -V` output once
and then silently gets a different interpreter two steps later.

We keep the same shape but bound it:

* only an allowlist of variables is captured (never the whole environment),
* anything whose *name* looks like a credential is dropped even if allowlisted,
* the project virtualenv is detected and placed at the front of PATH,
* three explicit policies so an operator can narrow further.

The snapshot is inert data: it is recorded as an audit event and handed to
``run_shell`` as the child environment. Nothing here executes anything.
"""

from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from blank_api.services.workspace import mask_path

POLICY_INHERIT = "inherit"
POLICY_MINIMAL = "minimal"
POLICY_STRICT = "strict"
POLICIES = (POLICY_INHERIT, POLICY_MINIMAL, POLICY_STRICT)

# 最小可用集合：够跑 python/node/git，同时不把宿主机私货带进子进程。
MINIMAL_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    # 只有 SYSTEMROOT 不够：字体缓存/部分 Windows API 会读 SystemDrive 拼路径。
    # 缺失时它们把字面 `%SystemDrive%` 当相对目录，在工作区里造出一棵
    # `%SystemDrive%/ProgramData/Microsoft/Windows/Caches` 垃圾树。
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "PYTHONIOENCODING",
    "PYTHONPATH",
    "NODE_OPTIONS",
    "VIRTUAL_ENV",
    # 国内包镜像与开关：用户显式配过的镜像必须能穿过 allowlist，
    # 否则会被"补默认值"覆盖成清华源（见 apply_domestic_mirrors）。
    "PIP_INDEX_URL",
    "UV_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "npm_config_registry",
    "BLANK_DOMESTIC_MIRRORS",
)

# strict：只要 PATH 与语言运行时必需项，不继承任何用户自定义变量。
STRICT_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
)

# 名字像密钥就一律丢弃——allowlist 也会被误配，这里是最后一道闸。
SECRET_NAME = re.compile(
    r"(?i)(api[_-]?key|secret|token|passw|credential|private[_-]?key|session[_-]?key|cookie|auth)"
)
SECRET_VALUE = re.compile(r"(?i)^(?:sk-|ghp_|gho_|xox[baprs]-|akia|eyJ)[A-Za-z0-9_\-\.]{8,}")

MAX_PATH_ENTRIES = 40

# 上游 Uje：``if(e.effortLevel!==void 0)n.CLAUDE_EFFORT=e.effortLevel``。
# 钩子命令与 Bash 的子进程环境里都带这个键，模型写的脚本、用户配的钩子
# 才能读到"这一轮实际生效的档位"。
CLAUDE_EFFORT_ENV = "CLAUDE_EFFORT"


def apply_effort(env: dict[str, str], effort: str) -> dict[str, str]:
    """把本轮的思考强度写进子进程环境。

    只在**确实裁决出了档位**时才写这个键：没档位就不给，钩子/命令里读不到
    就是"这一轮没有档位"，而不是一个空串、也不是上一轮的残留。
    """
    level = str(effort or "").strip()
    if not level:
        return env
    return {**env, CLAUDE_EFFORT_ENV: level}


def _policy_from_env(env: dict[str, str] | None = None) -> str:
    raw = str((env or os.environ).get("BLANK_SHELL_ENV_POLICY") or "").strip().lower()
    return raw if raw in POLICIES else POLICY_MINIMAL


def _looks_secret(name: str, value: str) -> bool:
    if SECRET_NAME.search(name):
        return True
    return bool(value and SECRET_VALUE.match(value))


def filter_env(env: dict[str, str], *, policy: str = POLICY_MINIMAL) -> dict[str, str]:
    """Project an environment down to the policy's allowlist, minus credentials."""
    if policy == POLICY_INHERIT:
        return {key: value for key, value in env.items() if value and not _looks_secret(key, value)}
    keep = STRICT_KEYS if policy == POLICY_STRICT else MINIMAL_KEYS
    return {
        key: env[key]
        for key in keep
        if env.get(key) and not _looks_secret(key, env[key])
    }


# 国内包镜像：pip / uv / npm 默认走境内源，装包不再卡在 pypi.org。
# 只补**缺省值**——用户或运维显式设置过的变量一律不动；BLANK_DOMESTIC_MIRRORS=0 可关闭。
# 这是"适配国内应用"的一部分：子进程里的包管理器不开箱即用，任务第一步就会超时。
DOMESTIC_MIRRORS = {
    "PIP_INDEX_URL": "https://pypi.tuna.tsinghua.edu.cn/simple",
    "UV_INDEX_URL": "https://pypi.tuna.tsinghua.edu.cn/simple",
    "UV_DEFAULT_INDEX": "https://pypi.tuna.tsinghua.edu.cn/simple",
    "npm_config_registry": "https://registry.npmmirror.com",
}


def domestic_mirrors_enabled(env: dict[str, str] | None = None) -> bool:
    raw = str((env or os.environ).get("BLANK_DOMESTIC_MIRRORS") or "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


def apply_domestic_mirrors(env: dict[str, str], *, enabled: bool | None = None) -> dict[str, str]:
    """给子进程补国内包镜像；已有值不覆盖，显式关闭时原样返回。"""
    if enabled is None:
        enabled = domestic_mirrors_enabled(env)
    if not enabled:
        return env
    out = dict(env)
    for key, value in DOMESTIC_MIRRORS.items():
        if not out.get(key):
            out[key] = value
    return out


def detect_venv(root: Path) -> str:
    """Return the interpreter path of a project virtualenv, or ''."""
    for relative in (
        Path(".venv") / "Scripts" / "python.exe",
        Path(".venv") / "bin" / "python",
        Path("venv") / "Scripts" / "python.exe",
        Path("venv") / "bin" / "python",
    ):
        candidate = root / relative
        if candidate.exists():
            return str(candidate)
    return ""


def venv_bin_dir(interpreter: str) -> str:
    if not interpreter:
        return ""
    return str(Path(interpreter).parent)


@dataclass(frozen=True)
class ShellSnapshot:
    """Environment a thread plans against; recorded once per run."""

    cwd: str
    policy: str = POLICY_MINIMAL
    shell: str = ""
    python: str = ""
    venv: str = ""
    path_entries: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    created_at: str = ""
    # True 表示 venv 被前置进了 PATH，命令里的 python 会解析到项目解释器
    venv_pinned: bool = False

    def env_for(self, policy: str | None = None) -> dict[str, str]:
        """Child-process environment. `policy` may narrow, never widen.

        Widening would be a privilege escalation: a run started under `strict`
        must not gain variables just because a tool asked for `inherit`.
        """
        chosen = self.policy if not policy else policy
        order = {name: index for index, name in enumerate(POLICIES)}
        if order.get(chosen, 0) < order.get(self.policy, 0):
            chosen = self.policy
        env = dict(self.env)
        if chosen != self.policy:
            env = filter_env({**self.env, **os.environ}, policy=chosen)
            env = apply_domestic_mirrors(env, enabled=domestic_mirrors_enabled())
        return env

    def as_dict(self) -> dict:
        """审计视图：不给变量值，也不给主机绝对路径。

        这份快照进事件流、证据包和全文索引。一条 Windows 开发机的 PATH 有二十几条，
        里面全是 `C:\\Users\\<用户名>\\...` 这种目录——原样入账等于把操作者的装机结构和
        用户名广播给所有能看到这个任务的人。掩码只有一处口径：`workspace.mask_path`
        （和治理快照、指令层引用共用同一个函数）；本机要看真路径就打开 expose_workspace_paths。
        """
        return {
            "cwd": mask_path(self.cwd),
            "policy": self.policy,
            "shell": mask_path(self.shell) if self.shell else "",
            "python": mask_path(self.python) if self.python else "",
            "venv": mask_path(self.venv) if self.venv else "",
            "venv_pinned": self.venv_pinned,
            "path_entries": [mask_path(item) for item in self.path_entries],
            "env_names": sorted(self.env),
            "created_at": self.created_at,
        }


def capture(
    root: str | Path,
    *,
    env: dict[str, str] | None = None,
    policy: str | None = None,
) -> ShellSnapshot:
    """Take a snapshot of the environment commands will actually run in."""
    source = dict(env if env is not None else os.environ)
    chosen = policy or _policy_from_env(source)
    workspace = Path(root).resolve()
    venv = detect_venv(workspace)
    filtered = filter_env(source, policy=chosen)
    filtered = apply_domestic_mirrors(filtered, enabled=domestic_mirrors_enabled(source))

    pinned = False
    bindir = venv_bin_dir(venv)
    if bindir:
        current = filtered.get("PATH", "")
        parts = [item for item in current.split(os.pathsep) if item]
        if bindir not in parts:
            parts.insert(0, bindir)
            filtered["PATH"] = os.pathsep.join(parts)
            pinned = True
        filtered.setdefault("VIRTUAL_ENV", str(Path(venv).parent.parent))

    entries = tuple(item for item in filtered.get("PATH", "").split(os.pathsep) if item)
    shell = source.get("COMSPEC") or source.get("SHELL") or ""
    return ShellSnapshot(
        cwd=str(workspace),
        policy=chosen,
        shell=shell,
        python=venv or sys.executable,
        venv=venv,
        path_entries=entries[:MAX_PATH_ENTRIES],
        env=filtered,
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
        venv_pinned=pinned,
    )
