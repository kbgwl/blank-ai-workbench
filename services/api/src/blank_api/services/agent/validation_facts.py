"""校验通道的事实判定：改没改、跑没跑、算不算测试失败。

这些函数只读工具结果列表与工作区路径，不依赖图节点或模型；
从 graph.py 抽出来，让「按事实校验」的口径独立可测。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from blank_api.services.agent.git_scope import _in_scratchpad
from blank_api.services.tools.testing import is_pytest_no_tests

# 会改动工作区的工具。校验只对「改过东西」的任务有意义，
# 问一句「你好」也去跑 pytest 的话，沙箱不可用时任务会被判成失败——
# 用户看到的就是「输入了没反应 / 执行失败」，而实际上模型已经正常回复了。
MUTATING_TOOLS = frozenset(
    {
        "apply_patch",
        "edit_file",
        "write_file",
        "notebook_edit",
        "create_file",
        "delete_file",
        "move_file",
    }
)

# 环境类失败：命令根本没跑起来，而不是跑了之后报错。这类结果不能当作"测试没过"。
_ENVIRONMENT_MARKS = (
    "SandboxUnavailable",
    "沙箱不可用",
    "docker",
    "Docker",
    "系统找不到指定的路径",
    "is not recognized as an internal or external command",
    "不是内部或外部命令",
)


def _environment_blocked(payload: dict) -> bool:
    """这次工具失败是不是"环境起不来"造成的。

    区别很重要：测试真的跑了但没过 → 代码有问题，该修；环境起不来 → 代码没问题，
    该改设置。把后者判成失败，用户会去翻一段本来就对的代码。
    """
    if str(payload.get("status") or "") in ("ok", "awaiting_approval", "denied"):
        return False
    text = f"{payload.get('message') or ''} {payload.get('output') or ''}"
    return any(mark in text for mark in _ENVIRONMENT_MARKS)


def _changed_paths(results: list[dict]) -> list[str]:
    paths: list[str] = []
    for item in results:
        if not item.get("ok"):
            continue
        data = item.get("data") or {}
        path = data.get("path")
        if path and (data.get("change_type") or item.get("tool") in MUTATING_TOOLS):
            paths.append(str(path))
    return paths


def _mutation_count(results: list[dict]) -> int:
    """成功写动作的条数（**不含 scratchpad**）。

    用它而不是「第几条工具结果」当校验的覆盖戳：收尾前的 scratch 隔离会从
    ``tool_results`` 里删条目，下标会整体前移，被覆盖区间就错了（方向是少报过期）。

    scratch 两侧都要排除：盖戳时把它算进去、判定时又把它删掉，计数一降，
    之后的真实写入就可能被掩盖——那正是这次要修的形态。
    """
    total = 0
    for item in results:
        if not _is_mutation(item):
            continue
        if _in_scratchpad(str((item.get("data") or {}).get("path") or "")):
            continue
        total += 1
    return total


# 单文件指纹上限：再大就不读内容，退化成 size+mtime。
_FINGERPRINT_MAX_BYTES = 1_000_000


def _file_fingerprint(path: Path) -> str:
    """文件内容指纹；读不了就返回可区分的原因，不要静默当"没变"。"""
    try:
        stat = path.stat()
    except OSError:
        return "missing"
    if stat.st_size > _FINGERPRINT_MAX_BYTES:
        return f"big:{stat.st_size}:{int(stat.st_mtime_ns)}"
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"


def _fingerprints(root: str | None, paths: list[str]) -> dict[str, str]:
    """给一批改动文件取指纹。拿不到工作区根就返回空——那是"无从判断"，不是"没变"。

    scratchpad / 计划目录这类 harness 自有路径不取指纹：写动作计数那边已经排除它们，
    两路判据必须用同一套口径，否则「盖戳时算、收尾时被移走」会变成一次误报的过期。
    """
    if not root or not paths:
        return {}
    base = Path(root)
    result: dict[str, str] = {}
    for name in paths:
        if _in_scratchpad(name):
            continue
        try:
            result[name] = _file_fingerprint(base / name)
        except (OSError, ValueError):
            continue
    return result


def _is_mutation(item: dict) -> bool:
    """这条工具结果是不是一次成功的写动作。"""
    if not isinstance(item, dict) or not item.get("ok"):
        return False
    data = item.get("data") or {}
    return item.get("tool") in MUTATING_TOOLS or bool(data.get("change_type"))


def _mutated_after(results: list[dict], entry: dict) -> bool:
    """``entry`` 之后还有没有成功的写动作。用身份找位置，避免两份相同结果认错。"""
    index = next((i for i in range(len(results) - 1, -1, -1) if results[i] is entry), -1)
    if index < 0:
        return False
    return any(_is_mutation(item) for item in results[index + 1 :])


# 测试型命令的两张脸：跑测试框架，或跑名字里带 test/selftest/verify 的脚本。
# 后者是模型自测最常见的形态（UI 基准：`node _selftest.js` 22/22 通过）。
_TEST_RUNNER = re.compile(
    r"(?i)(?:^|[\s;&|(])("
    r"pytest(?:\.exe)?(?:\s|$)|"
    r"python[0-9.]*\s+-m\s+(?:pytest|unittest)\b|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test\b|"
    r"npx\s+(?:jest|vitest|mocha|playwright)\b|"
    r"(?:jest|vitest|mocha|phpunit|ctest)(?:\s|$)|"
    r"go\s+test\b|cargo\s+test\b|dotnet\s+test\b|mvn\s+(?:-\S+\s+)*test\b|"
    r"gradlew?(?:\.bat)?\s+test\b|node\s+--test\b"
    r")"
)
_TEST_FILE = re.compile(
    r"(?i)(?:^|[\s;&|])(?:node|python[0-9.]*|py|bash|sh|pwsh|powershell|zsh)\s+"
    r"[\"']?([^\s\"';&|]+\.(?:js|mjs|cjs|ts|tsx|py|sh|ps1))\b"
)
_TEST_NAME_HINTS = ("selftest", "self_test", "_test", "test_", ".test.", ".spec.", "check", "verify")


def _is_test_command(command: str) -> bool:
    text = str(command or "")
    if not text.strip():
        return False
    if _TEST_RUNNER.search(text):
        return True
    for match in _TEST_FILE.finditer(text):
        name = match.group(1).replace("\\", "/").rsplit("/", 1)[-1].lower()
        if any(hint in name for hint in _TEST_NAME_HINTS):
            return True
    return False


def _self_run_validation(results: list[dict]) -> dict | None:
    """把本轮最后一次改动之后真正跑过的测试型 shell 命令当作校验结论。

    模型常自己写脚本自测（`node _selftest.js`），但校验通道原先只认 run_tests，
    于是 22/22 全过、交付里仍写「未做自动化校验」。这里补上这条证据链：
    只看最后一次写动作之后的那条测试命令；没有退出码（被拒、超时）不算证据；
    非零退出判 ``failed`` 进修复回路，而不是一律 skipped。
    """
    last_index = -1
    command = ""
    for index in range(len(results) - 1, -1, -1):
        item = results[index]
        if not isinstance(item, dict) or str(item.get("tool") or "") != "run_shell":
            continue
        data = item.get("data") or {}
        text = str(data.get("command") or "")
        if _is_test_command(text):
            last_index = index
            command = text
            break
    if last_index < 0:
        return None
    if any(_is_mutation(item) for item in results[last_index + 1 :]):
        return None
    item = results[last_index]
    data = item.get("data") or {}
    exit_code = data.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        return None
    if exit_code == 5 and is_pytest_no_tests(
        command, f"{item.get('output') or ''} {data.get('stdout') or ''}"
    ):
        # 没收集到测试 ≠ 测试失败：这不是「当前代码好不好」的证据，交给后面的
        # run_tests / 跳过判定，别把模型引去修一个不存在的 bug。
        return None
    passed = item.get("status") == "ok" and exit_code == 0
    return {
        "command": command,
        "passed": passed,
        "status": "ok" if passed else "failed",
        "exit_code": exit_code,
        "summary": {},
        "output_tail": str(item.get("output") or data.get("stdout") or "")[-2000:],
        "source": "self_run",
    }


def _tests_were_working(results: list[dict]) -> bool:
    """本轮有没有过一次跑通的 run_tests。

    有就说明测试配置**本来可用**。之后再报「未识别到测试命令」不是环境没配测试，
    而是这一轮把 package.json / pytest 配置改坏了：v0.11.2 §7 真机先 npm test 通过
    （seq 131），后面 8 次改动把 package.json 弄成非法 JSON，最后一次校验通道却把
    「未识别到测试命令」一律判 skipped，任务带着「页面未修好」的交付文本判了 succeeded。
    """
    return any(
        str(item.get("tool") or "") == "run_tests"
        and str(item.get("status") or "") == "ok"
        for item in results
        if isinstance(item, dict)
    )


def _test_command_detected(session: Any) -> bool | None:
    """工作区里有没有 run_tests 能识别的测试配置；拿不到根目录时返回 None。

    与 ``tools.testing.detect_test_command`` 同源——run_tests 不传 command 时用的
    就是它，所以「检测不到」与工具回执里那句「未识别到测试命令」不会漂移。
    返回 None 表示判不了，调用方按老路径走，不自行下结论。
    """
    root = getattr(getattr(session, "context", None), "root", None)
    if root is None:
        return None
    from blank_api.services.tools.testing import detect_test_command

    try:
        return detect_test_command(root) is not None
    except OSError:
        return None


def _skipped_validation(
    reason: str, *, command: str = "", output_tail: str = "", skip_code: str = ""
) -> dict:
    """构造「本次没有自动化校验」的结论。

    ``passed`` 必须是 ``None`` 而不是 ``True``。控制流走 ``status == "skipped"``
    （见 route_after_validation、resolve_status），压根不看这个字段；它是**证据**，
    会进 ``validation.completed`` 事件、任务 extra 和前端时间线。写成 True 就等于
    对用户说"测试跑过且通过了"，而实际上一行都没跑——正是 AGENTS 里禁止的
    「把没验过说成验过」。收成一个函数也是为了这个：新增跳过分支时没法各写一遍 True。

    ``skip_code`` 是给 Verifier 读的机器可读原因：skipped 本身说明不了代码好坏，
    但「隐藏测试被移出后 pytest exit 5」和「本轮把测试配置改坏」在旧规则里长得
    一样（2026-11-16 coding-008 t2 实测）。原因字符串会变，语义不变。
    """
    validation = {
        "command": command,
        "passed": None,
        "status": "skipped",
        "exit_code": None,
        "summary": {},
        "output_tail": output_tail,
        "skipped_reason": reason,
    }
    if skip_code:
        validation["skip_code"] = skip_code
    return validation
