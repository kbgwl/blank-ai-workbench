"""审查范围的确定性 git 事实：base/head/merge-base 与四组路径。

这些函数只跑只读 git 命令、拼路径，不读图状态、不写库；从 graph.py 抽出来，
让交付与审查共用同一份口径，也把 subprocess 调用集中在一处。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from blank_api.services import plan_mode

# 审查范围是每轮固定成本，路径只列前若干个；计数仍然完整。
_REVIEW_PATHS_SHOWN = 25
_REVIEW_SCOPE_LIMIT = 200


def _in_scratchpad(path: str) -> bool:
    """路径是否落在 harness 自己的暂存区：提示词已说明那片目录不属于交付物。

    计划文件（``.blank/plans/``）也算在内：它是计划模式的中间产物，不是用户要的
    交付件。算进"改动：N 个文件"会让每份计划凭空多出一个文件，而后收拾时它反正
    会被移出工作区。
    """
    rel = str(path).replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if rel == plan_mode.PLAN_DIR or rel.startswith(plan_mode.PLAN_DIR + "/"):
        return True
    return rel == ".blank/scratchpad" or rel.startswith(".blank/scratchpad/")


def _git_text(root: str, *args: str) -> str:
    """跑一条 git 只读命令并取单值输出；拿不到（非仓库/git 不可用）返回空串。"""
    try:
        done = subprocess.run(  # noqa: S603 - 参数由本模块构造
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _git_path_list(root: str, *args: str) -> list[str]:
    """跑一条带 ``-z`` 的 git 路径命令，按 NUL 切；失败返回空列表（不猜）。"""
    try:
        done = subprocess.run(  # noqa: S603 - 参数由本模块构造
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    return [part for part in done.stdout.split("\0") if part.strip()]


def _git_base_sha(root: str | None) -> str:
    """任务开始时的 HEAD。审查范围里的 baseSha 用它，绝不在审查时现取。"""
    if not root:
        return ""
    return _git_text(str(root), "rev-parse", "HEAD")


def _scope_relative(path: str, prefix: str) -> str:
    """把 git 输出的仓库相对路径换算成工作区相对路径，并排除 harness 自有目录。"""
    rel = str(path or "").replace("\\", "/").strip()
    while rel.startswith("./"):
        rel = rel[2:]
    if prefix:
        if rel == prefix:
            return ""
        if not rel.startswith(prefix + "/"):
            return ""
        rel = rel[len(prefix) + 1 :]
    if not rel or rel.startswith(".blank/") or _in_scratchpad(rel):
        return ""
    return rel


def _review_git_facts(root: str | None, base_sha: str = "") -> dict:
    """审查前的确定性范围：baseSha / headSha / mergeBaseSha + 四组路径。

    对齐 DeepSeek Harness 的 ``change-scope``：只输出事实（sha 与路径），
    不读 diff 内容、不做语义判断。committed 以任务开始时的 HEAD 为基，
    这样模型在任务里自己提交过也能看见。
    """
    if not root:
        return {}
    base = Path(root)
    try:
        if not base.is_dir():
            return {}
    except (OSError, ValueError):
        return {}
    repo = _git_text(str(base), "rev-parse", "--show-toplevel")
    if not repo:
        return {}
    try:
        prefix = base.resolve().relative_to(Path(repo).resolve()).as_posix()
    except (OSError, ValueError):
        return {}
    if prefix == ".":
        prefix = ""
    head = _git_text(repo, "rev-parse", "HEAD")
    resolved_base = str(base_sha or "").strip() or head
    merge_base = (
        _git_text(repo, "merge-base", resolved_base, head)
        if resolved_base and head
        else ""
    )
    raw_groups = {
        "committed": (
            _git_path_list(repo, "diff", "--name-only", "-z", f"{resolved_base}..{head}")
            if resolved_base and head and resolved_base != head
            else []
        ),
        "staged": _git_path_list(repo, "diff", "--cached", "--name-only", "-z"),
        "unstaged": _git_path_list(repo, "diff", "--name-only", "-z"),
        "untracked": _git_path_list(repo, "ls-files", "--others", "--exclude-standard", "-z"),
    }
    groups: dict[str, list[str]] = {}
    for name, paths in raw_groups.items():
        kept: list[str] = []
        for path in paths:
            rel = _scope_relative(path, prefix)
            if rel and rel not in kept:
                kept.append(rel)
            if len(kept) >= _REVIEW_SCOPE_LIMIT:
                break
        groups[name] = kept
    return {
        "repository_root": repo,
        "base_sha": resolved_base,
        "head_sha": head,
        "merge_base_sha": merge_base,
        "paths": groups,
    }


def _short_sha(value: str) -> str:
    text = str(value or "").strip()
    return text[:12] if text else "无"


def _render_git_scope(facts: dict) -> str:
    groups = facts.get("paths") or {}
    lines = [
        "确定性范围（git 硬事实，只给边界，不做语义判断）：",
        f"仓库根：{facts.get('repository_root') or ''}",
        (
            f"baseSha: {_short_sha(facts.get('base_sha'))}  "
            f"headSha: {_short_sha(facts.get('head_sha'))}  "
            f"mergeBaseSha: {_short_sha(facts.get('merge_base_sha'))}"
        ),
    ]
    for key, label in (
        ("committed", "已提交"),
        ("staged", "已暂存"),
        ("unstaged", "未暂存"),
        ("untracked", "未跟踪"),
    ):
        paths = list(groups.get(key) or [])
        shown = paths[:_REVIEW_PATHS_SHOWN]
        line = f"- {label}（{len(paths)}）：" + ("无" if not paths else "、".join(shown))
        if len(paths) > len(shown):
            line += f" …另有 {len(paths) - len(shown)} 个"
        lines.append(line)
    return "\n".join(lines)
