"""Runtime 层任务子包 —— ``runtime.agent_task``。

职责：每次用户提交消息创建一个 Task（CLAUDE.md §5.2）。
Task 重试时 Task ID 不变，改为创建新的 Run 并递增 ``attempt``
（``attempt`` 落在 ``runtime.agent_run``）。

边界：只做数据映射；Task 生命周期、状态转换、调度属 Runtime 层，
Agent 侧的决策属 Harness 层。
"""
