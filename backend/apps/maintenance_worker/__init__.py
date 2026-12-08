"""Maintenance Worker 入口 —— 消费恢复请求并执行恢复动作。

（Phase 2.0d · 切片 D · EA-2D0-T09 · ADR-0044 D18 / D19）

**这个进程做什么** —— 消费「请来恢复这个 Task」的请求，执行恢复动作
（旧 Run 标 ``LOST`` → Task 两跳重排队 → 登记新 attempt 的派发事件），
顺带补登记缺失的 Checkpoint 引用、标记失联 Worker、检出消息缺口。

**这个进程不做什么** —— 不判定（Scheduler 的事）、不执行 Agent 图
（Agent Worker 的事）、不实现 DLQ 消费者（运维范畴）。

**它内嵌一个 Outbox 投递器** —— 恢复请求事件的投递不能只住在
Agent Worker 里，否则 **Agent Worker 全挂时恢复能力自己停摆**
（ADR-0044 D18 的自指问题）。

**依赖边界** —— Maintenance Worker 是**跨层边界上的宿主进程**：
承担 Runtime 职责，并在内部装配所需组件。它**不 import** ``harness``
与 ``langgraph``（守卫规则十二：``runtime/`` 不得 import ``langgraph``，
组合层读 Checkpointer 走受控适配）。
"""
