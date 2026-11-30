"""Tool registry: which tools the model can currently see.

Both Codex and Claude Code stopped sending every tool on every turn. With 40+
tools the schema list itself costs thousands of tokens per call and measurably
degrades tool choice, so they keep a small always-on core and let the model pull
the rest in by describing what it wants (Codex: ``tool_search``; Claude:
deferred tool loading).

The policy lives here, in one table, not spread across fifteen tool modules:

* ``CORE_TOOLS`` — what the agent needs to do anything at all.
* ``DEFERRED_TOOLS`` — capabilities that only matter some of the time (version
  control, the network, memory search, sub-agents). Visible after a search hit.

* ``PROFILE_LEAN`` — a shorter menu for models the router judged weak. Same
  principle as the core/deferred split, one level down: fewer near-duplicate
  entries means fewer wrong picks, and the schema payload shrinks on *every*
  turn.

Three invariants:

* **Deferral is presentation only.** A deferred tool is still registered, still
  risk-scored and still goes through the same approval path. Hiding a tool must
  never become a way to bypass policy.
* **Activation is per session.** Loading ``web_search`` in one task does not
  leak into another task's tool list.
* **Trimming never takes capability away.** Anything the lean profile hides is
  one ``tool_search`` away, and what was activated stays activated across a
  profile switch — a model that just pulled ``run_tests`` in must not lose it
  on the next step.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from blank_api.services.tools.base import ToolDefinition

# 核心工具：没有它们连"看、改、跑、问、记计划"都做不了
CORE_TOOLS = frozenset(
    {
        "tool_search",
        "update_plan",
        # 结构化目标是计划的上位：先定"算什么算做完"，再排步骤。
        # 放进核心集合，lean 视图才不会只剩一张没有判据的步骤清单。
        "set_goal",
        # 进出计划模式与 update_plan 同属"规划"：lean 视图要成对带上它们，
        # 而 lean 只许从核心集合里裁剪——留在核心集合外就破了那条不变量。
        "enter_plan_mode",
        "exit_plan_mode",
        "request_user_input",
        "read_file",
        "list_files",
        "glob",
        "search_code",
        "apply_patch",
        # Claude Code 的核心编辑面：精确替换与整文件写入。apply_patch 仍保留，
        # 大批量改动或 Codex 风格的补丁优先用它。
        "edit_file",
        "write_file",
        "run_shell",
        "run_tests",
        # 写完前端必须能自己看一眼：这条不在核心面里，模型就只能靠猜、
        # 或者去起 electron 硬跑（真机轨迹里连崩五次）。眼睛属于"看"这半边的基本件。
        "browser_check",
        # Skill 加载入口属于核心面：清单在系统提示里（见 graph.initial_messages），
        # 没有这条工具模型就只能看见名字、拿不到正文。lean 视图只从核心集合裁剪，
        # 所以它必须在这张表里，否则"弱模型也能照流程做"就只写在注释里。
        "skill",
        "write_notes",
        "read_notes",
    }
)

# 按需加载：用得着才出现，省掉每轮都重复的 schema 成本
DEFERRED_TOOLS = frozenset(
    {
        "git",
        "web_search",
        "web_fetch",
        "memory_search",
        "memory_write",
        "spawn_agent",
        "spawn_agents",
        # 续聊只在「已经把子代理派出去、还想追问」时才用得上，属于同一类按需能力。
        "send_message",
        # 工作树会话只在用户明确要求隔离时用；常驻会把"要不要开一棵树"塞进每轮菜单。
        "enter_worktree",
        "exit_worktree",
        "restore_worktree",
        # 工作流脚本只在用户明确要求多代理编排时才该出现；默认收着，靠 tool_search 拉。
        "workflow",
        # 监控是"盯住一个还在输出的东西"的专门能力，不是每轮都要用的常驻工具。
        "monitor",
        # 办公文档读写只在用户明确要 Word/Excel/PPT 时才用；常驻会白背三份 schema。
        "doc_read",
        "doc_write",
        # MCP 资源四工具与 Claude 一样 shouldDefer：只有接了服务端、又真想读资源时才出现。
        "list_mcp_resources",
        "read_mcp_resource",
        "read_mcp_resource_dir",
        "refresh_mcp_tools",
        # LSP 与 Claude 一样 shouldDefer：代码智能不是每轮都要用，且要本机先配好语言服务器。
        "lsp",
        # ── 以下四类是"只在特定场景才用"的家族，每轮都发一遍 schema 是纯底噪 ──
        # 实测：一个普通编程任务的首屏上下文里，工具说明 23,670 字符、任务内容 1,000 字符，
        # 说明书占了 59%。这四类合计约 9,000 字符（工具说明的 25%），而在日常编程里
        # 一次都未必用得上；它们都还在 tool_search 里，一句话就能拉回来。
        # 定时任务：只有用户明说"每天/每周/稍后提醒"才会用。
        "cron_create",
        "cron_delete",
        "cron_list",
        "schedule_wakeup",
        # 团队（多机器人协作）：只有建了团队之后才用得上。
        "team_status",
        "team_create_bot",
        "team_update_bot",
        "team_add_member",
        "team_remove_member",
        "team_assign_task",
        # Skill 市场与提案：只有用户明确要装技能、找技能或沉淀做法时才用；
        # 普通编程任务不必每轮背这近 2k 字符的 schema，tool_search 能拉回来。
        "propose_skills",
        "find_skills",
        "install_market_skill",
        "list_curated_skills",
        # 任务台账 / notebook / REPL / report_findings 刻意**不**收进来：
        # 它们各自有测试钉着「常驻但不算核心」（不在 CORE、但在 full 视图里可见）。
        # 那是有意的产品判断——report_findings 藏在 tool_search 后面，模型就不会
        # 在交付时用上它；notebook_edit 同理。预算不够就別从这几样身上省。
    }
)

# 工具说明（description + input_schema）的字符预算。
#
# 这个数是量出来的，不是拍的：一个普通编程任务的**首屏**上下文里，工具说明 23,670 字符、
# 任务内容 1,000 字符——说明书占了 59%，而它每一步都要重发一遍。把四类"只在特定场景
# 才用"的家族改成按需加载之后降到 16,382 字符（首调 prompt 19,631 → 16,156 token）。
#
# 预算按实测重设过一次：17,000 那版是靠把 notebook / repl / report_findings / 任务台账
# 也收起来才达到的，而那四类各有测试钉着「常驻但不算核心」——那是有意的产品判断
# （report_findings 藏在 tool_search 后面，模型交付时就不会用它）。
# 现在只收 cron 与团队两族（1,735 + 1,685 字符）：可见 44→34、25,355→21,935 字符。
# 留 22,500 的余量：新增工具要能被看见，但每加一个都得先想清楚它配不配常驻。
# B10 给 browser_check 增加 settle_ms（动作后自动等待）约 +100 字符；
# 这是交付可靠性的一部分，预算调到 22,700，仍低于收敛前的 25,355。
# v4 1a（2026-11-25）：Skill 市场四工具改为按需，并压缩 run_shell /
# request_user_input / search_code / edit_file / update_plan / set_goal /
# task_update / propose_skills / report_findings 的重复文案；可见 34→30、
# 22,694→约 19,457 字符。预算跟着收到 20,000，新增常驻工具仍要单独论证。
# 判据见 `tests/test_tool_budget_v427.py`，超了会红。
SCHEMA_BUDGET_CHARS = 20_000

# 外部工具的命名空间前缀（MCP）。它们数量不固定、schema 由别人的服务端决定，
# 一律先收着，靠 tool_search 拉——否则接三个服务端就能把每轮的提示词撑爆，
# 而且下面的"未登记的默认常驻"规则会静默把它们全放进来。
DEFERRED_PREFIXES = ("mcp__",)

# 文档-only 任务不需要的入口：任务台账、子代理、技能发现、浏览器、notebook/REPL、
# 计划模式与审查上报。它们不是被删除，而是这一轮**不装配**——README 任务不该
# 每一步都为 34 个工具说明书付 token（T25 真机：首调 17,250 token，其中工具
# 说明 22,467 字符）。write_file/edit_file/read_file/run_tests/run_shell 仍保留。
DOCS_ONLY_EXCLUDED = frozenset(
    {
        "task_create",
        "task_get",
        "task_update",
        "task_list",
        "task_output",
        "task_stop",
        "list_agents",
        "propose_goal",
        "propose_skills",
        "find_skills",
        "install_market_skill",
        "list_curated_skills",
        "report_findings",
        "notebook_edit",
        "repl",
        "browser_check",
        "enter_plan_mode",
        "exit_plan_mode",
    }
)

# 搜索别名：模型说"跑测试""提交""查资料"时也要命中，不能只认英文名
ALIASES: dict[str, tuple[str, ...]] = {
    "git": ("git", "提交", "版本", "分支", "commit", "diff", "log", "stash"),
    "run_tests": ("测试", "用例", "test", "pytest", "验证"),
    "browser_check": ("浏览器", "打开页面", "截图", "页面报错", "控制台", "browser", "screenshot", "render"),
    "web_search": ("联网", "上网", "搜索", "查资料", "资料", "网页", "search", "web", "internet"),
    "web_fetch": ("抓取", "上网", "网页", "链接", "抓", "fetch", "url", "http"),
    "memory_search": ("记忆", "历史", "上次", "以前", "memory", "recall"),
    "doc_read": ("读文档", "读取文档", "文档内容", "word", "excel", "ppt", "docx", "xlsx", "pptx", "pdf", "office"),
    "doc_write": ("写文档", "生成文档", "做ppt", "做表格", "输出word", "输出excel", "word", "excel", "ppt", "docx", "xlsx", "pptx", "office"),
    "memory_write": ("记住", "记忆", "长期记忆", "别忘", "remember", "memory"),
    "write_notes": ("笔记", "交接", "记录", "notes"),
    "read_notes": ("笔记", "交接", "notes"),
    "spawn_agent": ("子代理", "子任务", "委派", "并行", "subagent", "delegate"),
    "spawn_agents": ("子代理", "并行", "多路", "同时", "fanout", "parallel", "subagent"),
    "workflow": (
        "工作流",
        "多代理",
        "多 agent",
        "编排",
        "workflow",
        "ultracode",
        "fan out",
        "orchestrate",
    ),
    "send_message": ("续聊", "追问", "继续问", "接着查", "子代理", "send message", "continue agent"),
    "list_agents": ("子代理", "代理列表", "谁在跑", "agents", "list agents"),
    "apply_patch": ("修改", "编辑", "patch", "写文件", "替换"),
    "edit_file": ("修改", "编辑", "替换", "edit", "replace", "精确修改"),
    "write_file": ("写文件", "新建", "整文件", "覆盖", "write", "create", "保存"),
    "notebook_edit": (
        "notebook",
        "ipynb",
        "jupyter",
        "单元格",
        "笔记本",
        "cell",
        "notebook edit",
    ),
    "run_shell": ("命令", "shell", "执行", "终端", "bash"),
    "monitor": (
        "监控",
        "监听",
        "盯",
        "实时",
        "日志",
        "watch",
        "monitor",
        "tail",
        "stream",
    ),
    # REPL 常驻但不占核心档：它是最省轮次的多步组合入口，模型说"写段脚本串起来"要能直接看见。
    "repl": (
        "repl",
        "javascript",
        "js",
        "脚本",
        "一段代码",
        "组合",
        "批量调用",
        "循环调用",
        "eval",
        "script",
        "batch",
    ),
    "search_code": ("搜索代码", "查找", "grep", "search"),
    "glob": ("找文件", "文件列表", "按名找", "glob", "通配符", "*.py"),
    "request_user_input": ("提问", "询问", "确认", "ask"),
    "update_plan": ("计划", "步骤", "plan", "todo"),
    "task_create": ("任务", "任务清单", "待办", "步骤", "task", "todo", "create task"),
    "task_get": ("任务", "任务详情", "依赖", "task", "get task", "blocked by"),
    "task_update": (
        "任务",
        "任务状态",
        "完成",
        "标记完成",
        "依赖",
        "task",
        "update task",
        "blocked by",
        "blocks",
    ),
    "task_list": ("任务", "任务清单", "待办", "进度", "task", "task list", "todo"),
    "set_goal": ("目标", "验收标准", "算做完", "goal", "done when", "objective"),
    "skill": ("skill", "技能", "工作流", "流程", "检查清单", "slash command"),
    "report_findings": (
        "代码审查",
        "审查发现",
        "审查结论",
        "报告发现",
        "问题清单",
        "review",
        "findings",
        "report findings",
    ),
    "enter_worktree": ("worktree", "工作树", "隔离目录", "新分支", "enter worktree"),
    "exit_worktree": ("worktree", "工作树", "退出工作树", "合并工作树", "exit worktree", "keep", "remove"),
    "restore_worktree": ("worktree", "工作树", "回滚", "撤销改动", "恢复基准", "restore", "rollback", "revert"),
    "enter_plan_mode": ("计划模式", "先调研", "只读", "plan mode", "enter plan"),
    "exit_plan_mode": ("退出计划", "开始执行", "确认计划", "exit plan", "plan approved"),
    "cron_create": (
        "定时",
        "提醒",
        "日程",
        "预约",
        "每天早上",
        "每周",
        "cron",
        "schedule",
        "reminder",
    ),
    "cron_delete": ("取消定时", "删除提醒", "取消提醒", "cancel cron", "delete cron"),
    "cron_list": ("定时任务", "提醒列表", "日程列表", "cron list", "list crons"),
    "schedule_wakeup": (
        "唤醒",
        "稍后再看",
        "过一会再查",
        "循环",
        "轮询",
        "wakeup",
        "wake me",
        "loop",
    ),
    "list_mcp_resources": (
        "mcp",
        "资源",
        "资源列表",
        "服务端资源",
        "resource",
        "resources",
        "list resources",
    ),
    "read_mcp_resource": (
        "mcp",
        "资源",
        "读取资源",
        "读文件",
        "resource",
        "read resource",
    ),
    "read_mcp_resource_dir": (
        "mcp",
        "资源",
        "目录",
        "列举目录",
        "directory",
        "resource dir",
        "read resource dir",
    ),
    "refresh_mcp_tools": (
        "mcp",
        "刷新",
        "刷新工具",
        "工具列表",
        "refresh",
        "refresh tools",
    ),
    "lsp": (
        "lsp",
        "代码智能",
        "定义",
        "跳转定义",
        "引用",
        "谁用了",
        "谁调用",
        "符号",
        "悬停",
        "调用层级",
        "implementation",
        "definition",
        "references",
        "hover",
        "symbols",
        "call hierarchy",
    ),
}

MAX_SEARCH_RESULTS = 6
# 低于这个分数说明只是描述里蹭到了同一个词（最多 +18），不该为它增加每一轮的 schema 成本。
# 别名命中（+25 起）才算真的想要这个能力。
MIN_SCORE = 24
# 检索工具自己不参与检索：它本来就在可见列表里，把它当结果返回纯属噪音
EXCLUDE_FROM_SEARCH = frozenset({"tool_search"})

# 同一轮里可以真正并发执行的工具：无副作用、不写盘、不改会话状态。
#
# 为什么单独一张表，而不是复用 permissions.READ_ONLY_TOOLS：那张表的语义是
# "计划模式允许用什么"，里面含 update_plan（改计划）、tool_search（改可见工具集）、
# request_user_input（等用户）—— 这三个都不是只读，并发跑会互相踩状态。
#
# git 也刻意排除：它的只读子命令确实只读，但同一张表里也挂着 commit / push，
# 按工具名放行等于把写操作混进了并行批次。
PARALLEL_SAFE_TOOLS = frozenset(
    {
        "read_file",
        "list_files",
        "glob",
        "search_code",
        "read_notes",
        "memory_search",
        "list_agents",
        "web_search",
        "web_fetch",
        # 只带一份数据回执、不碰工作区与会话状态；审查时可以和安全读并行跑。
        "report_findings",
        # 只读数据库里的定时任务清单，不登记/不取消；和别的只读工具并发安全。
        "cron_list",
        # 资源三读只拿服务端数据回来；refresh 会改本地工具表，故意不在这里。
        "list_mcp_resources",
        "read_mcp_resource",
        "read_mcp_resource_dir",
        # LSP 九操作全部只读（Claude 的 isReadOnly/isConcurrencySafe 都为真）：
        # 并发跑几条查询不会互相踩状态，服务端自己按文档排队。
        "lsp",
    }
)

# ---- 档位视图 ---------------------------------------------------------------
#
# 路由已经知道「这一步大概多难、该花多少」，工具表却一直是同一份。Codex 三代
# 协议之间的差异本质上就是这件事：给弱模型的菜单越短，它选错的概率越低；而省下
# 的 schema token 是每一轮都在付的，不是只付一次。
#
# 削减规则不是「随手少给几个」，而是「每类能力留一个代表」：
#
#   看    read_file / list_files / search_code
#   改    apply_patch / run_shell
#   规划  update_plan / request_user_input
#   出口  tool_search
#
# 被拿掉的都是「已保留工具的专门化」或「长会话便利」：
#   run_tests、git  —— run_shell 的专门化。模型说"跑测试""提交"时，
#                      tool_search 的别名表会直接把它们拉回来。
#   write_notes / read_notes —— 服务于跨窗口交接；撑不到交接那一步的模型，
#                      写出来的笔记也没有信息量。
#
# 新加的工具默认只在 full 档出现，要进 lean 必须显式登记。这是有意的：lean 是
# 一份白名单，"忘了登记"应该表现为「弱模型看不到」，而不是菜单被悄悄扩写。
PROFILE_FULL = "full"
PROFILE_LEAN = "lean"
PROFILES = (PROFILE_FULL, PROFILE_LEAN)

LEAN_TOOLS = frozenset(
    {
        "tool_search",
        "update_plan",
        "set_goal",
        "request_user_input",
        "read_file",
        "list_files",
        "glob",
        "search_code",
        "apply_patch",
        # 精确替换是弱模型最省事的一条改文件路径；整文件写入靠 apply_patch 也能做，
        # 不在 lean 里再占一格。
        "edit_file",
        "run_shell",
        # 清单里列了 Skill，就必须留一条加载它的路——弱模型最需要照现成流程做，
        # 只给清单不给工具，等于告诉它"有说明，但你看不到"。
        "skill",
        # 进出计划模式必须成对出现：只给 enter 会让弱模型进去之后出不来。
        "enter_plan_mode",
        "exit_plan_mode",
    }
)

_TOKEN_SPLIT = re.compile(r"[^0-9A-Za-z_\u4e00-\u9fff]+")


def _terms(text: str) -> list[str]:
    return [item.lower() for item in _TOKEN_SPLIT.split(text or "") if item]


class ToolRegistry:
    """Session-scoped view over the full tool set."""

    def __init__(
        self,
        tools: Sequence[ToolDefinition],
        *,
        core: Iterable[str] | None = None,
        activate_all: bool = False,
    ) -> None:
        self._tools: dict[str, ToolDefinition] = {tool.name: tool for tool in tools}
        self._order: list[str] = [tool.name for tool in tools]
        names = set(self._tools)
        if activate_all:
            self._core: set[str] = set(names)
        else:
            requested = set(core) if core is not None else set(CORE_TOOLS)
            # 核心集合里可能有本次没有注册的名字（例如子代理只拿到一部分工具）
            self._core = {name for name in requested if name in names}
            # 未在 DEFERRED_TOOLS 里声明的工具默认常驻，避免"新增工具却忘了登记"变成隐形 bug。
            # 外部工具（mcp__ 前缀）是例外：它们的数量与 schema 都不由我们决定，
            # 常驻会让提示词随"用户装了几个服务端"一起膨胀。
            self._core |= {
                name
                for name in names
                if name not in DEFERRED_TOOLS and not name.startswith(DEFERRED_PREFIXES)
            }
        # 切档时要回到的基准。没有它，从 lean 切回 full 就再也找不回原本的核心集合。
        self._base_core: set[str] = set(self._core)
        # 子代理拿到的本来就是一小撮白名单，再按档位裁一层只是重复劳动，
        # 而且会把它和主会话的工具视图搞成两个互相矛盾的版本。
        self._fixed = activate_all
        self.profile = PROFILE_FULL
        self._active: set[str] = set()
        # 场景级禁用（scenarios.py）：被禁的工具从可见、待加载与检索里同时消失，
        # tool_search 也捞不回来——否则"只读场景"会被一次检索变成可写。
        self._excluded: set[str] = set()

    @property
    def excluded(self) -> frozenset[str]:
        """场景级禁用的工具名（scenarios.py）。可见、待加载、检索之外的一层。"""
        return frozenset(self._excluded)

    # -- 档位 ---------------------------------------------------------------
    def set_profile(self, profile: str) -> bool:
        """切换工具档位视图，返回「可见集合是否真的变了」。

        只动下发列表，不动 ``_active``：已经用 tool_search 拉进来的工具切档后
        仍然可见——否则弱模型刚把能力拿回来，下一步又被夺走，表现就像工具丢失。

        返回布尔值是因为调用方要拿它决定发不发事件：每一步都发一条
        ``tools.scoped`` 只会把活动流刷满，而真正有信息量的只有"变了"的那一次。
        """
        if profile not in PROFILES:
            raise ValueError(f"未知的工具档位：{profile}")
        if self._fixed or profile == self.profile:
            return False
        before = set(self._core)
        self.profile = profile
        if profile == PROFILE_LEAN:
            self._core = {name for name in self._base_core if name in LEAN_TOOLS}
        else:
            self._core = set(self._base_core)
        return self._core != before

    # -- 查询 ---------------------------------------------------------------
    def exclude(self, names: Iterable[str]) -> list[str]:
        """把工具从本会话**彻底**禁用：可见、待加载、检索全部不可见。

        与 ``set_profile`` 不同，这不是档位视图——被排除的工具没有"切回来"的
        路径，因为场景是任务级属性，一轮内不会变。返回真正被禁的名字。
        """
        excluded = [name for name in names if name in self._tools and name not in self._excluded]
        self._excluded.update(excluded)
        return excluded

    def all(self) -> list[ToolDefinition]:
        return [self._tools[name] for name in self._order]

    def visible(self) -> list[ToolDefinition]:
        return [
            self._tools[name]
            for name in self._order
            if name not in self._excluded and (name in self._core or name in self._active)
        ]

    def visible_names(self) -> list[str]:
        return [tool.name for tool in self.visible()]

    def deferred_names(self) -> list[str]:
        return [
            name
            for name in self._order
            if name not in self._excluded
            and name not in self._core
            and name not in self._active
        ]

    def is_active(self, name: str) -> bool:
        if name in self._excluded:
            return False
        return name in self._core or name in self._active

    def activate(self, names: Iterable[str]) -> list[str]:
        """把工具加进本次会话的可见列表，返回真正新增的那些。"""
        added: list[str] = []
        for name in names:
            if (
                name in self._tools
                and name not in self._excluded
                and name not in self._core
                and name not in self._active
            ):
                self._active.add(name)
                added.append(name)
        return added

    # -- 热更新（MCP 工具刷新） --------------------------------------------
    def add(self, tools: Iterable[ToolDefinition]) -> list[str]:
        """装入新工具；同名工具就地换定义，保留顺序与激活状态。

        刷新一个 MCP 服务端时，大部分工具名字不变、schema 可能变了。按名字删了再加
        会把模型用 tool_search 拉出来的状态一并清掉，表现就像"工具自己跑了"。
        返回真正新出现的名字（同名替换不算新增）。
        """
        fresh: list[str] = []
        for tool in tools:
            is_new = tool.name not in self._tools
            self._tools[tool.name] = tool
            if not is_new:
                continue
            self._order.append(tool.name)
            if self._fixed or (tool.name not in DEFERRED_TOOLS and not tool.name.startswith(DEFERRED_PREFIXES)):
                self._core.add(tool.name)
                self._base_core.add(tool.name)
            fresh.append(tool.name)
        return fresh

    def remove(self, names: Iterable[str]) -> list[str]:
        """摘掉工具（服务端刷新后真的消失了）。返回真正被摘掉的名单。"""
        removed: list[str] = []
        for name in names:
            if name not in self._tools:
                continue
            del self._tools[name]
            if name in self._order:
                self._order.remove(name)
            self._core.discard(name)
            self._base_core.discard(name)
            self._active.discard(name)
            self._excluded.discard(name)
            removed.append(name)
        return removed

    # -- 检索 ---------------------------------------------------------------
    def _score(self, tool: ToolDefinition, terms: list[str], raw: str) -> int:
        name = tool.name.lower()
        description = (tool.description or "").lower()
        aliases = [item.lower() for item in ALIASES.get(tool.name, ())]
        score = 0
        for term in terms:
            if term == name:
                score += 100
            elif term in name:
                score += 40
            if any(term == alias for alias in aliases):
                score += 60
            elif any(term in alias for alias in aliases):
                score += 25
            elif any(alias in term for alias in aliases if len(alias) >= 2):
                # 中文没有词边界："查资料" 里包含 "资料"，"跑测试" 里包含 "测试"
                score += 40
            if term in description:
                score += 8
        # 整串命中（"run tests"）额外加权
        compact = raw.strip().lower()
        if compact and compact in name:
            score += 30
        if compact and compact in description:
            score += 10
        return score

    def search(self, query: str, limit: int = MAX_SEARCH_RESULTS) -> tuple[list[ToolDefinition], list[str]]:
        """Return matching tools and activate them.

        No match on a non-empty query returns an empty list on purpose: the model
        should be told "nothing matched" rather than handed a random catalog and
        left to guess.

        Results far behind the best hit are dropped: a tool that only shares one
        character with the query is noise, and adding it to the tool list costs
        every subsequent turn.
        """
        raw = (query or "").strip()
        bound = max(1, min(MAX_SEARCH_RESULTS, int(limit or MAX_SEARCH_RESULTS)))
        if not raw:
            # 空查询 = "都有什么能力可加载"，只列尚未加载的
            pending = [self._tools[name] for name in self.deferred_names()]
            return pending[:bound], self.activate(tool.name for tool in pending[:bound])
        terms = _terms(raw)
        scored: list[tuple[int, int, ToolDefinition]] = []
        for index, name in enumerate(self._order):
            if name in EXCLUDE_FROM_SEARCH or name in self._excluded:
                continue
            tool = self._tools[name]
            score = self._score(tool, terms, raw)
            if score > 0:
                scored.append((score, -index, tool))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if not scored:
            return [], []
        threshold = max(MIN_SCORE, int(scored[0][0] * 0.3))
        matched = [tool for score, _, tool in scored[:bound] if score >= threshold]
        added = self.activate(tool.name for tool in matched)
        return matched, added

    def as_dict(self) -> dict:
        return {
            "profile": self.profile,
            "visible": self.visible_names(),
            "deferred": self.deferred_names(),
            "active": sorted(self._active),
            "total": len(self._tools),
        }


def describe(tool: ToolDefinition) -> dict:
    return {
        "name": tool.name,
        "description": tool.description,
        "risk_level": tool.risk_level,
        "input_schema": tool.input_schema,
    }
