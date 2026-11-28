"""LangGraph 的共享状态形状。

单独成模块是为了让节点拆分不再依赖 graph.py：状态字段是图与节点的契约，
不应该和 6k 行的实现文件绑在一起。
"""

from __future__ import annotations

from typing import TypedDict


class AgentState(TypedDict, total=False):
    task_id: str
    # 动手前的快照 id：放在图状态里而不是只挂会话对象上，审批恢复/节点重放后
    # 收尾仍能拿它比对 shell 产生的改动。
    snapshot_id: str
    messages: list[dict]
    plan: list[str]
    steps: int
    repair_rounds: int
    shell_commands: list[str]
    remediation_rounds: int
    # 这一轮催过几次"别想太久，动手"。上限在 MAX_THINK_NUDGES。
    think_nudges: int
    gap_continue: bool
    # 计划里有要做的事，模型却只查看不动手：推回执行节点再催一轮。
    act_continue: bool
    act_nudges: int
    tool_results: list[dict]
    pending: list[dict]
    acceptance_results: list[dict]
    usage: dict
    validation: dict
    review: dict
    review_rounds: int
    summary: str
    status: str
    error: dict
    # 步数预算已耗尽：此后只能取证与总结，不能再进入修复回路，否则图会空转到递归上限。
    budget_exhausted: bool
    # 前端 UI 自检失败已经用掉几次「预算尽后的保留修复」。只保留一次：
    # 不修 UI 是交付缺陷，但也不能拿无底洞预算去反复修同一个页面。
    ui_repair_rounds: int
    # update_plan 写回的结构化计划（plan 保留为步骤文本，向后兼容）。
    plan_steps: list[dict]
    # 里程碑：[{id, title, status, step_ids}]。和 plan_steps 一起构成"做到哪了"的完整答案。
    milestones: list[dict]
    # 结构化目标 {objective, done_when, constraints, out_of_scope}。
    # 与 plan 的分工：goal 是判据，plan 是路径。收尾时拿 done_when 逐条对。
    goal_spec: dict
    # 模型判定这次不用动工作区，直接回答了（闲聊/概念提问），执行回合整段跳过。
    direct_answer: bool
    # 只读调研（征求意见类）：允许看，不允许改。执行节点据此把写类工具全部拒掉，
    # 交付也走「给判断」而不是「工作汇报」。
    readonly: bool
    # 派给子代理的那部分用量，与 `usage` 分开记。
    # `usage` 是 #33 的三级口径（单次/本回合/整个任务），说的始终是"这条线程自己花了多少"；
    # 把孩子的钱并进它，等于让"本回合"开始包含别人的回合——那三个数就不再可比了。
    # 分开记之后，预算看合计，三级口径仍然只说自己：两个问题都有答案，互不污染。
    delegated_usage: dict
    # v165 §4：结构化执行计划（plan_steps 是给用户看的步骤，manifest 是执行侧的
    # 风险/工具/预算/改版依据）。两者不能合并，前者要沿用旧 id 保住引用。
    plan_manifest: dict
    # v165 §7：当前自动修复轮次的系统侧指令，只进本轮模型调用，不写进用户历史。
    repair_hint: str
    # 读后写闸门的读状态（路径 → size/mtime_ns/sha256）。放在图状态里跟着检查点走：
    # 审批/提问会结束这次运行，恢复时是新会话，读过的文件不能因此"没读过"。
    file_reads: dict
    # 任务开始时的 HEAD：审查确定性范围（baseSha）以它为基。审批恢复沿用检查点，
    # 不会被「恢复时已经是新 HEAD」悄悄改写。
    base_sha: str
    # Stop 钩子这一轮是否被拦下、已经拦了几次。必须是声明的通道：langgraph 只合并
    # 状态里有的键，写在返回值里而没声明，第二次读到的就是"从没拦过"（stop_hook_active
    # 永远是 false，钩子会把自己的阻断当成第一次）。
    stop_blocked: bool
    stop_blocks: int
