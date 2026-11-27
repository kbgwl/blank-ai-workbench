"""前端交付闸门的纯判定：改了页面，就必须在最新代码上跑过 browser_check。

这些函数只读工具结果与路径，不依赖图节点或运行时；从 graph.py 抽出来，
让「哪些改动算前端、哪条 browser_check 才算数」独立可测。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from blank_api.services.agent.git_scope import _in_scratchpad
from blank_api.services.agent.validation_facts import _changed_paths, _is_mutation

# 改了这些扩展名，就等于改了用户会看见的东西。
# .js/.mjs/.cjs 单列：它既可能是页面脚本，也可能是服务端。只有任务文本像前端，
# 或它和 .html 同目录时才算前端，否则后端任务会被逼着开浏览器。
_UI_EXTENSIONS = frozenset({".html", ".htm", ".css", ".jsx", ".tsx", ".vue", ".svelte"})
_UI_SCRIPT_EXTENSIONS = frozenset({".js", ".mjs", ".cjs"})
_UI_HINTS = (
    "页面",
    "前端",
    "界面",
    "网页",
    "网站",
    "视图",
    "交互",
    "按钮",
    "样式",
    "布局",
    "看板",
    "仪表盘",
    "控制台",
    "ui",
    "ux",
    "html",
    "css",
)
_UI_IGNORED_PARTS = ("node_modules/", ".venv/", "dist/", "build/", "__pycache__/", ".blank/")


def _norm_rel(path: str) -> str:
    rel = str(path or "").replace("\\", "/").lower()
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.lstrip("/")


def _same_rel(left: str, right: str) -> bool:
    left, right = _norm_rel(left), _norm_rel(right)
    return bool(left and right) and (left == right or left.endswith("/" + right))


def _ui_changed_paths(results: list[dict], root: Any, objective: str) -> list[str]:
    """本轮改过的前端文件。判不出来就返回空列表，宁可不拦。

    直接命中 .html/.css/.jsx/.tsx/.vue/.svelte 的改动一定是前端；纯 .js 只有在
    任务文本带前端词，或同目录存在 .html 时才算。这样后端任务改一个 JS 不会被
    要求开浏览器，而 shopbench 那种 ``public/app.js`` 逃不掉。
    """
    changed = [
        path
        for path in _changed_paths(results)
        if not _in_scratchpad(path)
        and not any(part in _norm_rel(path) for part in _UI_IGNORED_PARTS)
    ]
    direct = [path for path in changed if Path(_norm_rel(path)).suffix in _UI_EXTENSIONS]
    if direct:
        return direct
    scripts = [path for path in changed if Path(_norm_rel(path)).suffix in _UI_SCRIPT_EXTENSIONS]
    if not scripts:
        return []
    text = str(objective or "").lower()
    if any(word in text for word in _UI_HINTS):
        return scripts
    base = Path(root) if root else None
    if base is not None:
        for rel in scripts:
            try:
                folder = (base / rel).parent
                if folder.is_dir() and next(folder.glob("*.html"), None) is not None:
                    return scripts
            except OSError:
                continue
    return []


def _browser_rows_after_last_ui_change(
    results: list[dict], ui_paths: list[str]
) -> list[dict]:
    """最后一次前端写入之后的 browser_check 回执。

    只有改完之后的检查才算数：先看一眼、再改坏，是「验过」最常见的假象。
    """
    last_ui_index = -1
    for index, item in enumerate(results):
        if not isinstance(item, dict) or not _is_mutation(item):
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        path = str(data.get("path") or "")
        if any(_same_rel(path, ui) for ui in ui_paths):
            last_ui_index = index
    return [
        item
        for item in results[last_ui_index + 1 :]
        if isinstance(item, dict) and str(item.get("tool") or "") == "browser_check"
    ]


# 浏览器起不来是环境问题，不是页面问题：和测试的 toolchain_missing 同口径，
# 不能因为本机没装 Chrome 就把一个没验过的前端判成"页面坏了"。
_BROWSER_UNAVAILABLE_MARKS = (
    "没有找到 node",
    "浏览器检查不可用",
    "探针脚本缺失",
    "浏览器没能启动",
    "没有找到浏览器",
)


def _browser_unavailable(rows: list[dict]) -> str:
    if not rows:
        return ""
    last = rows[-1]
    if last.get("ok") or str(last.get("status") or "") != "error":
        return ""
    text = str(last.get("output") or last.get("message") or "")
    if any(mark in text for mark in _BROWSER_UNAVAILABLE_MARKS):
        return text[:300]
    return ""


def _ui_verification_problem(
    browser_rows: list[dict], ui_paths: list[str]
) -> tuple[str, dict]:
    """前端自检有没有过。返回 (问题说明, 最后一条回执的数据)；空说明=通过。"""
    if not browser_rows:
        names = "、".join(ui_paths[:3]) + (" 等" if len(ui_paths) > 3 else "")
        return (
            f"本轮改了前端文件（{names}），但没有在最新代码上运行 browser_check。"
            "交付前必须打开页面走一遍真实动作，确认控制台零错误、关键交互可用。",
            {},
        )
    row = browser_rows[-1]
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    if not row.get("ok"):
        reason = str(row.get("message") or row.get("output") or "").strip()
        return (
            "browser_check 报告页面仍有问题"
            + (f"：{reason[:300]}" if reason else "（控制台报错、断言或动作不通过）"),
            data,
        )
    errors = [
        item
        for item in (data.get("console") or [])
        if isinstance(item, dict) and str(item.get("level") or "") == "error"
    ]
    if errors:
        first = str(errors[0].get("text") or "")[:200]
        return f"页面控制台还有 {len(errors)} 条错误：{first}", data
    failed = list(data.get("failed_requests") or [])
    if failed:
        first = failed[0] if isinstance(failed[0], dict) else {"url": str(failed[0])}
        return (
            f"页面还有 {len(failed)} 个请求失败：{first.get('url') or ''}"
            f"（{first.get('error') or '未知原因'}）",
            data,
        )
    # 「打开没报错」不等于「页面有东西」，也不等于「用起来对」：
    # 至少要有一次选择器断言（打开时有什么）和一次动作（点击/输入/刷新）。
    asserts = [item for item in (data.get("asserts") or []) if isinstance(item, dict)]
    if not asserts:
        return "浏览器检查只打开了页面，没有断言任何选择器；先确认打开时页面上真有什么。", data
    bad_asserts = [item for item in asserts if not item.get("ok")]
    if bad_asserts:
        first = bad_asserts[0]
        return (
            f"选择器 {first.get('selector') or ''} 断言不通过"
            f"（实际 {first.get('count')} 个，要 ≥{first.get('min')} 个）",
            data,
        )
    steps = [item for item in (data.get("steps") or []) if isinstance(item, dict)]
    if not steps:
        return (
            "浏览器检查没有走任何动作；至少加一条 reload，有交互的页面再点一次关键按钮，"
            "确认动作之后页面真的变了。",
            data,
        )
    bad_steps = [item for item in steps if not item.get("ok")]
    if bad_steps:
        first = bad_steps[0]
        return (
            f"页面动作不通过：{first.get('text') or first.get('do') or '未知步骤'}"
            f"（实际 {first.get('actual')}）",
            data,
        )
    return "", data
