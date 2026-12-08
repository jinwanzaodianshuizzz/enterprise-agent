"""Scheduler 入口 —— 周期触发恢复判定的后台进程。

（Phase 2.0d · 切片 D · EA-2D0-T08 · ADR-0044 D4 / D19）

**这个进程做什么** —— 周期扫描「哪些 Task 现在没人管了」，
并为命中的 Task **登记一条恢复请求事件**。

**这个进程不做什么** —— 不改 Task / Run 状态（状态推进只发生在执行侧）、
不消费消息、不执行 Agent 图、**不直连 RabbitMQ**
（MQ 抖动不停摆判定；ADR-0044 D19）。

**依赖边界** —— Scheduler 属 Runtime 侧职责，不参与 LLM 推理逻辑，
不实现业务工具。它**不 import** ``harness`` 与 ``langgraph``
（守卫规则十二）。
"""
