"""四行交付与结构化负载的事实来源：结论、改动、验证。

这些函数只读图状态、工具回执与 git 状态，不依赖节点或运行时；从 graph.py 抽出来，
让「正文说改了几个文件、证据页说几个」这类对账有同一份事实。
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from blank_api.services.agent.delivery import DeliveryFacts
from blank_api.services.agent.git_scope import _in_scratchpad
from blank_api.services.agent.validation_facts import (
    _fingerprints,
    _is_mutation,
    _mutation_count,
)


def _report_sections(report: str) -> tuple[str, str]:
    """把模型写的交付正文拆成「一句话结论」与「一个待办」。

    四行交付只要一句结果，不要整份汇报：结论段取第一个实质条目，下一步段取第一条。
    旧标题（已完成）与「未完成」继续识别——模型偶尔还按老格式写，认不出来就白丢结构。
    """
    conclusion = ""
    next_step = ""
    unfinished = ""
    section = ""
    for raw in str(report or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        heading = line.rstrip("：:").strip("-*# ")
        if heading in {"结论", "已完成", "完成"}:
            section = "conclusion"
            continue
        if heading in {"下一步", "后续", "需要你"}:
            section = "next"
            continue
        if heading in {"未完成", "未验证"}:
            section = "unfinished"
            continue
        text = line.lstrip("-*· ").strip()
        if not text:
            continue
        # 模型习惯在"下一步"里写「无」「暂无」：那不是待办，是"没有待办"。
        # 照抄会让交付固定多出一行「需要你：无」，§5 要求没有就整行隐藏。
        # 同理，「无需处理 / 不影响使用」是说明不是交办：写进「需要你」等于
        # 让用户去处理一件不用处理的事（daily-001 真机就被塞了这类句子）。
        if text.strip("。.；; ") in {"无", "没有", "暂无", "无需", "不需要", "无待办", "none", "n/a"}:
            continue
        if section in {"next", "unfinished"} and any(
            mark in text
            for mark in (
                "无需处理",
                "无需操作",
                "无需后续操作",
                "无后续操作",
                "不用处理",
                "无需理会",
                "不影响使用",
                "可以忽略",
            )
        ):
            continue
        # 生成文档/PPT 后让用户「打开看看排版」是可选项，不是接手任务。
        # 把它写进「需要你」会让一个已经写完的文件被判成未完成。
        if section in {"next", "unfinished"} and any(
            mark in text
            for mark in (
                "打开文件看",
                "打开看一遍",
                "看一下排版",
                "看一遍排版",
                "看看排版",
                "检查排版效果",
                "看看效果",
                "如需",
                "若要",
            )
        ):
            continue
        # 「改脚本再重跑」也是可选维护动作，不是交付前置条件。
        if (
            section in {"next", "unfinished"}
            and any(mark in text for mark in ("修改", "改脚本", "改文案"))
            and any(mark in text for mark in ("重跑", "重新运行", "重新生成", "再跑"))
        ):
            continue
        if section == "next" and not next_step:
            next_step = text
        elif section == "unfinished" and not unfinished:
            unfinished = text
        elif not conclusion:
            conclusion = text
    return conclusion, next_step or unfinished


def _change_facts(state: Any) -> tuple[list[str], int]:
    """改动事实：改到哪些文件（按首次出现顺序）、几处 Diff 段。

    只给计数时，用户拿到「3 个文件」没法验收「文件结构 + 怎么打开」；名字与入口
    都从工具结果来，仍然是事实而不是模型自述。

    `.blank/scratchpad/` 里的自测脚本不算改动：模型按提示词把它放那儿，它就不是
    交付物；算进去会让「改动：N 个文件」凭空多出几个用户没要的文件（真机任务
    a5e7dda8 里 3 个交付文件被写成 5 个）。按目录排除，不按文件名猜——根目录下
    用户点名的 `_selftest.js` 仍是交付物。
    """
    hunks_by_path: dict[str, int] = {}
    for item in state.get("tool_results") or []:
        if not item.get("ok"):
            continue
        data = item.get("data") or {}
        path = str(data.get("path") or "")
        if not path or _in_scratchpad(path):
            continue
        diff = str(data.get("diff") or "")
        if not diff and not data.get("change_type") and data.get("hunks") is None:
            continue
        # 新回执自带 hunk 数；老记录仍从 diff 数，交付口径不变。
        hunks = (
            int(data.get("hunks") or 0)
            if data.get("hunks") is not None
            else (sum(1 for line in diff.splitlines() if line.startswith("@@")) if diff else 0)
        )
        hunks_by_path[path] = max(hunks_by_path.get(path, 0), hunks)
    return list(hunks_by_path), sum(hunks_by_path.values())


def _changes_after_validation(
    validation: dict,
    state: Any,
    root: str | None = None,
    ignored: Iterable[str] = (),
) -> bool:
    """校验记录之后还有没有写动作，或它覆盖的文件是不是已经变了。

    三道判据，任一命中就算过期：

    1. **写动作计数**（``covered_mutations``）：之后又发生了成功的文件工具写。
       用计数不用下标，因为收尾前的 scratch 隔离会删条目、让下标整体前移。
    2. **内容指纹**（``covered_fingerprint``）：shell 里的 ``sed -i``、格式化器、
       代码生成器改的同一批文件，不经文件工具结果，只能靠内容比对发现。
    3. **旧记录兜底**（``covered_results``）：已落库的记录只有下标，按老口径判。

    三样都没有的极老记录返回 False——**不能因为缺字段就判成过期**，那会把历史上
    所有正常交付改成"未验证"。
    """
    results = state.get("tool_results") or []

    covered = validation.get("covered_mutations")
    if isinstance(covered, int) and not isinstance(covered, bool):
        if _mutation_count(results) > covered:
            return True
    else:
        # 兼容：只有下标戳的记录，仍按「下标之后有没有写动作」判。
        try:
            index = int(validation.get("covered_results"))
        except (TypeError, ValueError):
            index = None
        if index is not None and any(_is_mutation(item) for item in results[index:]):
            return True

    fingerprint = validation.get("covered_fingerprint")
    if root and isinstance(fingerprint, dict) and fingerprint:
        current = _fingerprints(root, list(fingerprint.keys()))
        for name, digest in fingerprint.items():
            now = current.get(name)
            if now is None:
                # 这一路根本没取到（路径被 harness 自有目录过滤掉）——无从判断，跳过。
                continue
            if now == "missing":
                # 文件真没了。两种可能：收尾把它挪走了（harness 动作，不算改动），
                # 或者校验后被人删了（算改动）。知道挪走了哪些，才谈得上区分。
                if name in ignored:
                    continue
                return True
            if now != digest:
                return True
    return False


def _deleted_paths(root: str | None, ignored: Iterable[str] = ()) -> list[str]:
    """工作区里被删掉的文件。

    工具结果只记"写过哪个文件"，``rm x.py`` 这种 shell 删除在里面一条都没有——
    于是交付里"改动 2 个文件"会漏掉那个真的消失了的文件。这里从 ``git status``
    的 D 状态补：只读一次，拿不到（不是仓库、git 不在）就返回空，不猜。
    """
    if not root:
        return []
    try:
        top = subprocess.run(  # noqa: S603 - 参数由本模块构造
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if top.returncode != 0:
            return []
        repo_root = Path(top.stdout.strip()).resolve()
        workspace = Path(root).resolve()
        try:
            prefix = workspace.relative_to(repo_root).as_posix()
        except ValueError:
            return []
        if prefix == ".":
            prefix = ""
        done = subprocess.run(  # noqa: S603 - 参数由本模块构造
            [
                "git",
                "-c",
                "core.quotePath=false",
                "status",
                "--porcelain",
                "-z",
                "-uall",
                "--",
                ".",
            ],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    skip = {str(name) for name in ignored}
    deleted: list[str] = []
    parts = done.stdout.split("\0")
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if len(entry) < 4:
            continue
        status, relative = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            index += 1
        if "D" not in status:
            continue
        # git status 在子目录里也回 repo 根相对路径：必须先把工作区前缀剥掉，
        # 否则任务跑在仓库子目录时，会把仓库里别处的删除/改动算到它头上。
        if prefix:
            if relative != prefix and not relative.startswith(prefix + "/"):
                continue
            relative = relative[len(prefix) + 1 :]
        if not relative or relative in skip or _in_scratchpad(relative):
            continue
        if relative not in deleted:
            deleted.append(relative)
    return deleted


def _delivery_facts(
    report: str,
    state: Any,
    root: str | None = None,
    ignored: Iterable[str] = (),
    extra_paths: Iterable[str] = (),
) -> DeliveryFacts:
    """四行交付的事实来源：结论取模型段落首句，改动与验证取记录。

    只在这里拼一次，文本与结构化负载共用同一份事实——两处各拼一遍就会出现
    "正文说改了 3 个文件、证据页说 2 个"这种对不上的账。
    """
    conclusion, needs_user = _report_sections(report)
    validation = dict(state.get("validation") or {})
    command = ""
    exit_code: int | None = None
    verify_note = ""
    verify_stale = False
    verify_files: tuple[str, ...] = ()
    if validation and str(validation.get("status") or "") != "skipped":
        command = str(validation.get("command") or "").strip()
        raw_exit = validation.get("exit_code")
        if isinstance(raw_exit, int) and not isinstance(raw_exit, bool):
            exit_code = raw_exit
        # 校验之后又改了代码：这条记录已经不能代表最终状态。按未验证交付，
        # 否则「先跑测试再编辑」的任务会打印一行看起来合格的验证。
        if _changes_after_validation(validation, state, root, ignored):
            command = ""
            exit_code = None
            verify_stale = True
            verify_note = "校验之后又改了代码，需要重跑"
        else:
            verify_files = tuple(
                str(name) for name in (validation.get("covered_files") or []) if str(name).strip()
            )
    elif validation:
        # 跳过校验时把原因带进交付行：只写"没跑"而不说为什么，下一轮还是不知道怎么补。
        verify_note = str(validation.get("skipped_reason") or "").strip()
    # 前端自检是真实发生过的验证，不能因为没跑自动化测试就整句消失——
    # 否则交付只剩「未跑校验」，用户会以为页面根本没验过。它不占用「验证：」前缀，
    # 那一行仍然只给带退出码的自动化测试。
    ui_check = validation.get("ui_check")
    if isinstance(ui_check, dict) and str(ui_check.get("status") or "") == "passed":
        url = str(ui_check.get("url") or "").strip()
        asserts = int(ui_check.get("asserts") or 0)
        steps = int(ui_check.get("steps") or 0)
        detail = "，".join(
            part for part in (url, f"{asserts} 个断言 / {steps} 个动作") if part
        )
        ui_note = "已做浏览器自检（browser_check 通过" + (f"：{detail}" if detail else "") + "）"
        verify_note = f"{ui_note}；{verify_note}" if verify_note else ui_note
    files, hunks = _change_facts(state)
    # 改动边界要与校验盖戳同源：``covered_fingerprint`` 是"校验那一刻算过内容指纹的
    # 那几个文件"，shell 里新建/改动的文件也在里面，而工具结果里可能没有它们。
    # 只按工具结果算，交付里就会出现"总结说 3 个、证据说 4 个"——两处各拼一遍的老问题。
    paths = list(files)
    for name in sorted(str(item) for item in (validation.get("covered_fingerprint") or {})):
        if name and name not in paths:
            paths.append(name)
    # 删除也要算进边界：shell 里 rm 掉的文件不在工具结果里，只靠上面两路会漏。
    # 拿不到 git（不是仓库/没装）时这一路为空，边界就退化成"工具写过的那些"。
    for name in _deleted_paths(root, ignored):
        if name not in paths:
            paths.append(name)
    # shell 里 copy / python 生成的文件：工具回执没有 diff，靠快照比对补上。
    for name in extra_paths:
        text = str(name).strip()
        if text and text not in paths:
            paths.append(text)
    return DeliveryFacts(
        completed=conclusion,
        changed_files=len(paths),
        diff_count=hunks,
        verify_command=command,
        verify_exit=exit_code,
        needs_user=needs_user,
        verify_note=verify_note,
        verify_stale=verify_stale,
        verify_files=verify_files,
        files=tuple(paths),
        changed_paths=tuple(paths),
    )
