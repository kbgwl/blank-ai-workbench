"""审查输入边界与 done_when 对账：只输出事实，不替模型圆场。

这些函数只读工具回执与 git 范围，不依赖图节点或运行时；从 graph.py 抽出来，
让「审什么、算不算证明过」的判据独立可测。
"""

from __future__ import annotations

from typing import Any

from blank_api.services.agent.git_scope import (
    _in_scratchpad,
    _render_git_scope,
    _review_git_facts,
)


def _review_scope_detail(
    state: Any, root: str | None = None, base_sha: str = ""
) -> tuple[str, list[str], dict]:
    """审查的输入边界：工具回执口径 + git 四组路径的确定性范围。"""
    rows = [item for item in (state.get("tool_results") or []) if isinstance(item, dict)]
    files: dict[str, dict] = {}
    for row in rows:
        if not row.get("ok"):
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        path = str(data.get("path") or "")
        if not path or _in_scratchpad(path):
            continue
        kind = str(data.get("change_type") or "")
        diff = str(data.get("diff") or "")
        has_counts = "added" in data or "removed" in data
        if not kind and not diff and not has_counts:
            continue
        if has_counts:
            # 写类工具现在只回执计数，完整 diff 在 FileChange 里；老记录仍带 diff。
            added = int(data.get("added") or 0)
            removed = int(data.get("removed") or 0)
        else:
            added = sum(1 for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
            removed = sum(1 for line in diff.splitlines() if line.startswith("-") and not line.startswith("---"))
        entry = files.setdefault(path, {"kind": kind, "added": 0, "removed": 0})
        entry["added"] += added
        entry["removed"] += removed
        if kind:
            entry["kind"] = kind

    facts = _review_git_facts(root, base_sha)
    paths = list(files)
    if facts:
        for group in ("committed", "staged", "unstaged", "untracked"):
            for path in (facts.get("paths") or {}).get(group) or []:
                if path not in paths:
                    paths.append(path)
    blocks: list[str] = []
    if facts:
        blocks.append(_render_git_scope(facts))
    if files:
        lines = [
            f"- {path}（{info['kind'] or '修改'}，+{info['added']}/-{info['removed']} 行）"
            for path, info in files.items()
        ]
        blocks.append(
            "本轮工具回执的改动（按写类工具回执统计，行数为 +新增/-删除）：\n"
            + "\n".join(lines)
        )
    if not blocks:
        return "本轮没有改动任何文件。", [], facts
    text = "\n\n".join(blocks)
    if paths:
        text += "\n\n审查只评上面列出的路径；清单外的问题不阻塞本轮交付。"
    return text, paths, facts


def _review_scope(state: Any, root: str | None = None, base_sha: str = "") -> tuple[str, list[str]]:
    """兼容入口：只要 (清单文本, 路径列表)；确定性范围的事实由 detail 版返回。"""
    text, paths, _ = _review_scope_detail(state, root, base_sha)
    return text, paths


# 审查模型可能换语言写状态；判定只认结果，不认措辞是否统一。
_DONE_MET = frozenset({"met", "passed", "covered", "satisfied", "满足", "通过"})


def _same_criterion(left: str, right: str) -> bool:
    """验收条件的文本对齐：先精确，再允许包含关系。只用于把审查条目对回原条件。"""
    a = " ".join(str(left or "").split())
    b = " ".join(str(right or "").split())
    if not a or not b:
        return False
    if a == b:
        return True
    return (len(a) >= 4 and a in b) or (len(b) >= 4 and b in a)


def _review_done_when(criteria: list[str], raw: Any) -> tuple[list[dict], list[str]]:
    """把审查模型的逐条判定对回 done_when，返回 (逐条结果, 未证明的条件)。

    确定性纪律：只有 status=met 且 evidence 非空才算证明过。缺条目、状态含糊、
    证据为空一律算未证明——这是交付判据，不按相似度替模型圆场，也不许用一句
    「已实现」当证据。
    """
    results = [{"text": text, "status": "missing", "evidence": ""} for text in criteria]
    assigned: set[int] = set()
    if isinstance(raw, list):
        for position, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            status = str(item.get("status") or "").strip()
            evidence = str(item.get("evidence") or "").strip()
            index = -1
            if text:
                for candidate, criterion in enumerate(criteria):
                    if candidate not in assigned and _same_criterion(text, criterion):
                        index = candidate
                        break
            if index < 0 and not text and position < len(criteria) and position not in assigned:
                index = position
            if index < 0:
                continue
            assigned.add(index)
            results[index] = {
                "text": criteria[index],
                "status": status or "missing",
                "evidence": evidence[:300],
            }
    unproven = [
        item["text"]
        for item in results
        if item["status"].strip().lower() not in _DONE_MET or not item["evidence"]
    ]
    return results, unproven
