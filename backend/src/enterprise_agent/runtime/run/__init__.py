"""Runtime 层执行子包 —— ``runtime.agent_run``。

职责：一个 Task 可以有多个 Run；Task 重试时 **Task ID 不变**，
创建新的 Run 并递增 ``attempt``（CLAUDE.md §5.2）。

边界：只做数据映射；Run 的状态转换、Lease 与 Worker 归属属 Runtime 层，
Agent 侧的执行决策属 Harness 层。
"""
