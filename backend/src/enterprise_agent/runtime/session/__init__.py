"""Runtime 层会话子包 —— ``runtime.agent_session``。

职责：一段独立持续的对话对应一个 Session（CLAUDE.md §5.2）。
同一个 Session 同一时刻最多只有一个活动 Run。

边界：只做数据映射；Session 的创建、归属判定属 Application 层，
并发控制与 Run 生命周期属 Runtime 层调度组件。
"""
