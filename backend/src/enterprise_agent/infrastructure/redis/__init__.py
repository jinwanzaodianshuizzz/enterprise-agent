"""Redis 基础设施访问层（Phase 0.5D-01 · EA-05D01-T03 / T04 · Issue #30 / #31）。

本包是 **Redis SDK 在本工程中的唯一合法归属** —— 任何位置（业务包 /
``shared/`` / 其它基础设施子包 / 组合层 ``apps/``）都不得直接 import
``redis``，由架构守卫在 CI 阶段拦下（``tests/unit/test_architecture_imports.py``
的**规则五**）。

**为什么归属必须是唯一的**：绕开本包自建裸 ``ConnectionPool``
会同时绕过 :class:`~enterprise_agent.infrastructure.redis.client.RedactedConnectionPool`
的 ``repr`` 脱敏，一次 ``logger.debug("pool=%s", pool)`` 就会把明文口令
写进日志（``CLAUDE.md`` §4 红线 11 / 14）。需要 Redis 客户端时，
经 ``application/api/deps.py`` 的 ``get_redis_client`` 取用。

**业务包要标注客户端类型时**，经本包转发：
``from enterprise_agent.infrastructure.redis.client import Redis``
—— 模块路径顶层是 ``enterprise_agent``，不构成「直接依赖 Redis SDK」。

**本阶段只建通路，不建业务语义**（Spec D5）：对外只暴露原生
``redis.asyncio.Redis`` 客户端与 ``ping()``；**不做** Key-Value 读写封装、
不做序列化策略、不建缓存框架 —— redis-py 的客户端 API 本身就是接口，
这一层一旦建立就会长期存在，代价远高于收益。

**Redis 不是事实来源**（基线 §13.4）：缓存 / Pub/Sub / 限流 / 协调用途，
不得用于任务、审批、消息历史与 Checkpoint 的唯一持久化存储。
"""

from __future__ import annotations

__all__: list[str] = []
