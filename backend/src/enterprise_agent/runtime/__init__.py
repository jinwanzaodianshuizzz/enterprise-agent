"""Agent Runtime Layer —— 可靠运行层。

职责：任务生命周期、并发调度、状态持久化、Worker 管理、执行恢复。

边界：**不参与 LLM 推理逻辑，不实现业务工具。**

包含模块：Session、Task、Run、Event、Checkpoint Coordinator、Scheduler、Lease、
Worker Pool、Recovery。

与 Harness 的交互：Runtime 提供 ``runtime.ports`` 下的窄接口，由 Harness 依赖；
Runtime 不反向依赖 Harness。Agent Worker 是跨层边界上的宿主进程，承担 Runtime
职责并在内部装配调用 Harness 的 Agent Engine。
"""
