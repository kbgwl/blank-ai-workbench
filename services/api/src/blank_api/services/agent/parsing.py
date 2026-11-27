"""模型输出的解析与收尾取文：计划、JSON、最后一段回答。

这些函数不依赖图状态或运行时，只吃字符串/消息列表；从 graph.py 抽出来，
让测试与节点都能直接引用，不再把 9k 行的图模块当工具箱。
"""

from __future__ import annotations

import json
import re

_PLAN_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.、)])\s*")


def _parse_plan(text: str) -> list[str]:
    steps: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        marker = _PLAN_MARKER.match(stripped)
        if not marker:
            continue
        cleaned = stripped[marker.end() :].strip()
        if len(cleaned) > 3:
            steps.append(cleaned[:200])
    return steps[:12]


def _plan_is_really_answer(plan: list[str], text: str) -> bool:
    """模型把「回答」写成了项目符号列表，别把它当执行计划。

    只要带 ``-`` / ``*`` / 编号，``_parse_plan`` 就会收进来；但回答问题的正文
    也常是这种排版（「**了解项目**：查看目录树…」）。判据是"像不像一步步的动作"：
    条目偏长、成句、带 Markdown 强调符号的，按回答处理，直接收尾把原文交给用户，
    而不是再拉模型跑一个执行回合、最后只交出一段自我总结。
    """
    if not plan:
        return True
    if any("**" in item or "`" in item for item in plan):
        return True
    long_items = sum(1 for item in plan if len(item) >= 50)
    if long_items * 2 >= len(plan):
        return True
    # 每条都在讲"是什么/有什么"，而不是"做什么"
    declarative = sum(
        1
        for item in plan
        if re.search(r"(：|:)\s*\S", item)
        and not re.match(r"^(运行|执行|修改|新建|检查|读取|打开|安装|生成|删除)", item)
    )
    return declarative * 2 >= len(plan) and len(plan) >= 2


def _extract_json(text: str) -> dict:
    """从模型输出里捞出第一个能解析的 JSON 对象。

    不能直接 find("{")..rfind("}")：模型常把 JSON 混在解释文字或 ```json 围栏里，
    中间夹着别的花括号时整段 json.loads 会失败，于是被判成"模型未返回 JSON"。
    """
    body = (text or "").strip()
    if not body:
        raise ValueError("模型未返回 JSON")
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    depth, start = 0, -1
    for index, char in enumerate(body):
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    parsed = json.loads(body[start : index + 1])
                except json.JSONDecodeError:
                    start = -1
                    continue
                if isinstance(parsed, dict):
                    return parsed
                start = -1
    raise ValueError("模型未返回 JSON")


def _last_assistant_text(messages: list[dict]) -> str:
    """取最后一条模型回复的正文。没有验收条件时这就是任务交付内容本身，
    否则界面上只会剩一句「任务执行完成」，看起来跟没回复一样。"""
    for item in reversed(messages or []):
        if item.get("role") != "assistant":
            continue
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            text = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") in (None, "text")
            ).strip()
            if text:
                return text
    return ""


def _first_answer_text(messages: list[dict], min_chars: int = 60) -> str:
    """取最早一段"真的有内容"的模型正文。

    没调过任何工具的任务，最后一条助手消息常是「任务已完成，本轮无文件改动」这类
    收尾套话；真正回答问题的内容在前面。宁可交付前面那段，也不要交自我总结。
    """
    for item in messages or []:
        if item.get("role") != "assistant":
            continue
        content = item.get("content")
        text = ""
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") in (None, "text")
            ).strip()
        if len(text) >= min_chars:
            return text
    return ""
