"""Runtime 层 Outbox 子包 —— ``runtime.outbox_event``。

职责：PG 与 MQ 之间使用 **Outbox Pattern**（CLAUDE.md §4.13）：
业务写入与事件登记同事务落库，消费端**必须幂等**。

边界：只做数据映射；事件登记、投递与重试属 Runtime 层 Event Manager，
消费端属 RabbitMQ 消费侧。
"""
