"""模型调用的重试、退路与续写判定：只读异常/响应，不碰会话状态。

这些函数从 graph.py 抽出来，为 AgentSession 外移减少耦合。
"""

from __future__ import annotations

import os
import random

from blank_api.services.models.base import ChatMessage, ModelAdapter, ModelError, ModelResponse
from blank_api.services.models.budget import output_ceiling

# 429 的重问策略：两次退避之后仍被拒，才把失败交回去。0.5s/1s 是刻意的短——
# 用户在等一次回答，退避的意义是熬过一时的拥塞，不是把界面挂在后台十分钟。
RATE_LIMIT_RETRIES = 2
RATE_LIMIT_BASE_DELAY_SECONDS = 0.5
# 供应商明说 `Retry-After: 1h` 时不能真的把界面挂一小时：退避最多 30s，超过就按 30s
# 再问一次，让供应商的第二次 429 去决定下一轮。等待多少进了事件（wait_ms/retry_after_ms），
# 被截断过这件事读得出来。
RATE_LIMIT_MAX_DELAY_SECONDS = 30.0


def _rate_limit_may_retry(error: ModelError, retries: int) -> bool:
    """只有 429 且还没用完重试次数才重问。

    5xx、超时、401/403/400 都不走这里：它们要么该由退路换形状，要么该立刻让用户看到原因。
    流式路径还要额外满足"一个字都还没出"——那个条件由调用点用 ``relay.chunks`` 判断。
    """
    return error.status == 429 and retries < RATE_LIMIT_RETRIES


def _rate_limit_delay(retry: int, retry_after: float = 0.0) -> float:
    """第 retry 次重试前的等待（retry 从 1 开始）。

    取「指数退避 0.5s、1s」与供应商 `Retry-After` 的较大者，再封顶到 30s：
    服务器已经说了多久后再来，就不该比它更早；但界面也不能为此无限期挂着。
    """
    backoff = RATE_LIMIT_BASE_DELAY_SECONDS * (2 ** (retry - 1))
    return min(RATE_LIMIT_MAX_DELAY_SECONDS, max(backoff, retry_after))


# 超时 / 断网 / 5xx 的重试预算。与 429 分开数：429 说的是"现在别问"，
# 这三类多是"这一次没连上"。预算 2 次（共三回），退避 0.4s/0.8s + 抖动，封顶 5s。
# 不做更多：模型调用是同步等待，重试太多等于把界面挂住；供应商真挂了，换备用模型
# （`FallbackAdapter`）比在同一个端点上磨更有效。
TRANSIENT_RETRIES = int(os.environ.get("BLANK_MODEL_TRANSIENT_RETRIES") or 2)
TRANSIENT_BASE_DELAY_SECONDS = 0.4
TRANSIENT_MAX_DELAY_SECONDS = 5.0

# 空流退路的总时限。退路是「同一番话换个问法」，不是长任务，所以它必须比正常调用短，
# 也不能跟着 BLANK_MODEL_TIMEOUT_SECONDS 一起变长。真机 01f1fa83（运维控制台题）：
# 流式回包为空后，整包退路按 1800s 超时、再重试两次，从空流到 task.failed 用了 90 分钟；
# 评测端 30 分钟先放弃，交付目录只剩 transcript。退路超时也不重试——同一端点已经
# 30 分钟没答，原样再问只会把界面继续挂住。
FALLBACK_TIMEOUT_SECONDS = float(os.environ.get("BLANK_FALLBACK_TIMEOUT_SECONDS") or 120)


def _fallback_budget(configured_seconds: float) -> float:
    """退路总时限：配置更短就用配置，否则封顶到 FALLBACK_TIMEOUT_SECONDS。

    配置为 0/负数按「没配」处理。封顶而不是取配置值，就是这条时限存在的理由：
    长跑实例会把 BLANK_MODEL_TIMEOUT_SECONDS 调到 1800，退路不能跟着变成半小时。
    """
    if not configured_seconds or configured_seconds <= 0:
        return FALLBACK_TIMEOUT_SECONDS
    return min(float(configured_seconds), FALLBACK_TIMEOUT_SECONDS)


# 限流的三类写法：有的适配器填 status=429，有的只在 code 里写限流（桩与部分网关）。
# 两种都必须落进「限流预算」而不是「网络预算」——否则同一笔限流会按两种语义各退一次。
RATE_LIMIT_CODES = frozenset({"rate_limited", "rate_limit", "too_many_requests"})


def _transient_may_retry(
    error: ModelError, retries: int, effects_before: int, effects_now: int
) -> bool:
    """这次失败该不该原样再问一遍。

    三个条件，缺一不可：

    1. **是可重试的失败**：超时、连不上、5xx、以及网关没给状态码的传输层失败。
       400/401/403/404 一律不重试——那是在拒我们的问法或身份，再来一遍还是同一句话。
    2. **预算没用完**。
    3. **这一笔没有产生任何副作用**：``effects_before`` 与 ``effects_now`` 必须相等。
       这条是"不能重复执行已经完成的非幂等工具"的落地判据——模型调用本身不会执行
       工具，但一旦哪天有人把"边流边派工具"接进来，这里就是那道闸。宁可让用户看到
       "模型超时"，也不要为了重试把一条 `rm` 跑两遍。
    """
    if retries >= TRANSIENT_RETRIES:
        return False
    if effects_before != effects_now:
        return False
    if error.status == 429 or (error.code or "") in RATE_LIMIT_CODES:
        # 限流有自己的预算与退避（听供应商的 Retry-After），不走这条。
        # 判据里带上 code 而不只看 status：有的适配器/桩只把限流写在 code 上，
        # 那样一笔 429 会来偷网络预算，两种退避语义混成一笔账。
        return False
    # 工具参数被 max_tokens 切在半截：原样重发只能让模型把同一个超长参数再写
    # 一遍、再切一遍（真机 a69c01d2 连发 6 次，每次都停在 10706 字）。它要走
    # _model_node 里的专门分支——放大预算或提示拆小，才可能跳出这个循环。
    if error.code == "model_stream_truncated":
        return False
    return bool(error.retryable)


def _transient_delay(retry: int) -> float:
    """指数退避 + 抖动。

    抖动是必要的：多个任务同时撞上一个挂掉的端点，齐步退避会在同一拍一起回来，
    把刚恢复的端点再打一遍。``retry`` 从 1 开始。
    """
    backoff = TRANSIENT_BASE_DELAY_SECONDS * (2 ** (retry - 1))
    jitter = random.uniform(0, backoff * 0.25)
    return min(TRANSIENT_MAX_DELAY_SECONDS, backoff + jitter)


def _fallback_can_help(error: ModelError) -> bool:
    """这一次流式失败，换成整包调用有可能变成成功吗？

    能：`model_stream_empty`（一行都解析不出来，多半是网关不认 stream）、
    `model_unreachable`（连接层面的失败，SSE 这条路被中间层掐了而普通 POST 通）、
    以及供应商拿 400 拒我们（400 是在拒**问法**，`stream` 这个参数常常就是被拒的那一个）。

    例外：流里收到过思考增量、只是没有正文。那说明流是通的，问题在"模型想了太久/只想不说"，
    换成整包只会把同一段思考再跑一遍，而且整包在整个思考期间一个字节都不发——
    真机 01f1fa83 就是这样从 8 分钟拖成 90 分钟的。

    不能：429 与 5xx（它说的是"现在别问"，与问法无关）、超时（再等一轮而已）、
    401/403/404（鉴权与模型名，换形状不改答案）、以及读不出状态码的任何失败——
    读不出就当作不能，宁可让用户立刻看到真实原因，不要为了"看起来在努力"多打一次请求。
    """
    if error.code == "model_stream_empty" and error.reasoning_events:
        return False
    if error.code in {"model_stream_empty", "model_unreachable"}:
        return True
    # 供应商拿 400 拒问法（常见是拒 `stream` 参数）时可以退回整包。
    # 注意：`classify_http_failure` 已经把「上下文超限」「模型名不存在」从 400 里分出去，
    # 它们不会命中这一条——那两种换形状也没用，不该多打一次请求。
    return error.code == "model_http_error" and error.status == 400


# 输出预算被思考吃光之后，最多再给它几次空间。一次是常态（推理模型第一次
# 容易估少），两次是上限；三次起基本可以断定不是预算问题，继续加只是把
# 同一段思考再跑一遍。
MAX_BUDGET_RECOVERIES = 2

# 被 max_tokens 切开之后最多接几次。Claude Code 的 `OKe=3` 就是
# 「首启一次 + 恢复三次」——这里承接同一口径：接到第三次还在被切，
# 说明该拆任务，不是该继续接。
MAX_CONTINUATIONS = 3

# 一次「正文为空」的响应最多戳几次。戳不回来就说明不是措辞问题。
MAX_THINKING_NUDGES = 2

# 下面三条文案逐字取自 Claude Code 2.1.271 的 `npt` / `ept` / `rpt` 常量
# （`chunk-mt3j1sch.js`）。措辞是有讲究的：不写「不许道歉、不许复述」，
# 模型会先道歉再把已经推给用户的正文重发一遍。
RESUME_PROMPT = (
    "Output token limit hit. Resume directly — no apology, no recap of what you were doing. "
    "Pick up mid-thought if that is where the cut happened. Break remaining work into smaller pieces."
)
# 只在「一个字的正文都没有、也没有工具调用」时发。它要的是可见输出，
# 不是「继续」——「继续」会被理解成接着想，于是再想一轮还是空的。
THINKING_ONLY_PROMPT = (
    "[Your previous response had no visible output. Please continue and produce a user-visible response.]"
)
# 流在半路断掉（有正文但被切断，或整段没活下来）时发。
TRUNCATED_PROMPT = (
    "Your response above was cut off mid-stream. Resume directly from where it stops — "
    "no apology, no recap. If none of it survived, answer the request from the start."
)
# 工具参数被输出上限切在半截（不是正文被切）时发。正文续写的 RESUME_PROMPT
# 在这里没用：模型会把同一个超长 write_file 参数原样再写一遍，再被切一次
# （真机 a69c01d2 连发 6 次，每次都停在 10706 字）。这条明确要求换写法。
TRUNCATED_TOOL_ARGS_PROMPT = (
    "Your last tool call was cut off while writing its arguments — the output token limit "
    "was reached mid-JSON, so the call did not run. Resume directly, no apology, no recap. "
    "Do not repeat the same oversized call: write the content in several smaller pieces "
    "(create the file with a short first chunk, then append the rest with edit_file), "
    "or keep each single call well under the output limit."
)
# 放大预算也救不回来时，最多再给几次「拆小重写」的机会。对齐 opencode 的
# CONTINUE_AFTER_OUTPUT_LIMIT 两次续写口径；再多次只会烧 token 不产生信息。
MAX_TOOL_ARGS_SPLIT_RECOVERIES = 2


def _output_budget_exhausted(error: ModelError) -> bool:
    """这次失败是"输出预算不够"，而不是"网关不认流"吗？

    两种证据，任一成立即可：
    * 流里收到过思考增量，但正文与工具调用都是空的——模型把额度想掉了；
    * 供应商明确说 ``finish_reason=length``。

    两者都没有就返回 False：那才是真的空流，该走整包退路，放大预算救不了它。
    """
    if error.code != "model_stream_empty":
        return False
    return bool(error.reasoning_events) or str(error.finish_reason or "").lower() == "length"


def _budget_exhausted_error(error: ModelError, adapter: ModelAdapter) -> ModelError:
    """把"空流"翻译成用户能据以行动的失败。

    原来的文案是「流式响应为空」，它把预算问题说成了网络问题：用户会去换网络、
    去查网关，而真正该做的是换模型或提高输出上限。这里把三件事写出来——
    思考收到了多少、上限是多少、下一步该改什么。
    """
    ceiling = output_ceiling(adapter.config.model)
    thinking = (
        f"收到 {error.reasoning_events} 个思考增量、{error.reasoning_chars} 字"
        if error.reasoning_events
        else "没有任何正文"
    )
    return ModelError(
        "model_reasoning_exhausted",
        f"模型把输出预算全用在思考上了：{thinking}，正文与工具调用都是空的；"
        f"{adapter.config.model} 的输出上限 {ceiling} 已用尽。"
        "换一个非推理模型，或把这个供应商的最大输出 token 调大。",
        reasoning_events=error.reasoning_events,
        reasoning_chars=error.reasoning_chars,
        finish_reason=error.finish_reason,
    )


def _continuation_wanted(response: ModelResponse) -> bool:
    """这一笔要不要接着写。

    只有「有正文、没有工具调用、结束原因是长度」才接：
    * 没有正文：那是预算问题，走放大预算，接也没东西可接；
    * 有工具调用：参数被切是另一条路（``model_stream_truncated``），接一句
      「继续」只会让模型重写一遍调用；
    * ``stop`` / ``tool_calls``：本来就写完了。
    """
    if response.tool_calls or not response.text.strip():
        return False
    return str(response.finish_reason or "").lower() in {"length", "max_tokens"}


def _with_continuation(chat: list[ChatMessage], text: str) -> list[ChatMessage]:
    """把「已经说出去的那一段」补进对话，再要它接着写。

    历史里必须有这段 assistant 正文：不带上，模型看不到自己写到哪，
    下一句会从第一句重新开始。
    """
    return [
        *chat,
        ChatMessage(role="assistant", content=text),
        ChatMessage(role="user", content=RESUME_PROMPT),
    ]


def _thinking_nudge_wanted(response: ModelResponse) -> bool:
    """这一笔是「只想不说」，而不是「什么都没说」。

    判据要求**确实想过**（``reasoning_chars > 0``）：那种"思考了一堆、正文一个字
    没有"的响应，催一句它就接着说；而连思考都没有的纯空白，催它等于再问一遍同样
    没话说的人——那种归 ``ask`` 的 ``model_empty_response`` 那道闸管（记一条可读
    事实、重试一次、仍空就判失败），两条路径分工不同，不能叠在一起。

    叠加的后果是真机上量到的：一次空白响应被这里连续催两次、再被 ``ask`` 催一次，
    四次调用全部落空，界面上看到的是"任务卡了两分钟然后失败"，而失败原因还写着
    空响应——多花的钱与多等的时间都没有对应的信息量。
    """
    if response.tool_calls or response.text.strip():
        return False
    return int(response.reasoning_chars or 0) > 0


def _with_thinking_nudge(chat: list[ChatMessage]) -> list[ChatMessage]:
    """在原对话后追加一条 meta 级别的催促，再发一次。

    故意不放进历史里的 assistant 空回复：空回复会强化「保持安静」，
    模型更容易接着什么都不说。
    """
    return [*chat, ChatMessage(role="user", content=THINKING_ONLY_PROMPT)]


def _blank_stream_without_reasoning(error: ModelError) -> bool:
    """空流，但一个思考增量都没收到。

    这不是预算被吃光（那种 ``reasoning_events > 0``），而是模型这一轮什么都没说：
    常见于网关在 ``end_turn`` 上给了个空 body。判断依据是结束原因是正常收尾，
    而不是长度截断——长度截断要放大预算，正常收尾要催一句。
    """
    if error.code != "model_stream_empty":
        return False
    if error.reasoning_events:
        return False
    return str(error.finish_reason or "").lower() in {"", "stop", "end_turn", "stop_sequence"}


def _join_continuation(carried: list[str], response: ModelResponse) -> ModelResponse:
    """把前几段与最后一段接成一份完整响应。

    只改正文。用量、结束原因、供应商 id 都用最后一段的：那才是这次真正
    收尾的一笔，前面几段的用量在各自那次调用里已经单独记过账了。
    """
    return ModelResponse(
        text="".join(carried) + response.text,
        usage=response.usage,
        model=response.model,
        tool_calls=response.tool_calls,
        finish_reason=response.finish_reason,
        reasoning_chars=response.reasoning_chars,
        response_id=response.response_id,
    )
