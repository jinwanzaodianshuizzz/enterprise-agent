"""Runtime 层消息子包 —— ``runtime.agent_message``。

职责：会话内的消息历史（基线 §13.4）。PostgreSQL 是消息历史的
**事实来源**（``CLAUDE.md`` §4 红线 5），Redis 不作为消息历史的持久化存储。

边界：只做数据映射与领域编排；消息与 Task / Run 的关联属 Phase 2，
消息的业务语义（哪些消息该落库）由 Application 层决定。
"""
