"""Scheduler 入口 —— 定时调度进程。

负责 Runtime 层 Scheduler 职责：定时任务的触发编排，以及超时检测、租约过期处理
等周期性维护工作。

故障恢复：Worker 崩溃或 Lease 过期后，由 Runtime 的恢复流程重新调度，Task 重试时
Task ID 不变、创建新的 Run 且 ``attempt`` 递增。恢复时以 Checkpointer 中实际可用的
状态为准，Checkpoint 引用信息由 Checkpoint Coordinator 修复。

依赖边界：Scheduler 属 Runtime 侧职责，不参与 LLM 推理逻辑，不实现业务工具。
"""
