"""Redis 资源（Infrastructure Layer）。

（Phase 0.5D-01 · EA-05D01-T04 · Issue #31）

**与 ``DatabaseResource`` 完全同构**（Spec D4）：连接池的生命周期必须挂在
进程的 lifespan 上 —— 进程启动时建客户端，进程退出时释放。放进业务模块里
「谁用谁建」会造成连接泄漏或重复建池。

本类实现 Application Layer 的 ``ManagedResource`` 协议（``start`` / ``stop``），
但**不导入**该协议：Infrastructure 层不得反向依赖 Application 层
（``CLAUDE.md`` §3 的依赖方向）。Python 的 Protocol 是结构化类型，
只要方法签名一致即可被 ``ResourceManager`` 接受。

**未启用时不产生任何 Redis 对象**（Spec D4）：未配置 ``EA_REDIS_URL`` 时
``start()`` 直接返回 —— 不建池、不建客户端、不报错。开发与单元测试环境
因此不需要 Redis 即可启动。

**Redis 不可用不得让 API 进程起不来** —— 惰性连接 + 未启用可容忍，
这两条共同构成「基础设施故障不被放大成接入层故障」的保证。
"""

from __future__ import annotations

from redis.asyncio import ConnectionPool, Redis

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redis.client import create_redis_client


class RedisResource:
    """Redis 连接池与客户端资源。

    * ``start()`` —— 建立连接池与客户端。**不建立连接**：
      redis-py 的连接池是惰性的，首次执行命令时才真正连库
      （Spec D3：Redis 故障不在启动阶段被放大成接入层故障）。
    * ``stop()`` —— 先 ``client.aclose()`` 再 ``pool.disconnect()``。
      必须幂等且不抛异常。
    """

    def __init__(self, settings: Settings) -> None:
        """构造资源。

        :param settings: 进程配置。
        """
        self._settings = settings
        self._pool: ConnectionPool | None = None
        self._client: Redis | None = None

    async def start(self) -> None:
        """建立连接池与客户端。

        未配置 ``EA_REDIS_URL`` 时**保持未启用状态**（不建池、不报错）——
        开发与单元测试环境因此不需要 Redis 即可启动。
        与数据库资源的差别是**有意的**：Redis 不是事实来源，生产环境
        也不强制配置（基线 §13.4 / Spec D2）。
        """
        if self._settings.redis_url is None:
            return
        pool, client = create_redis_client(self._settings)
        self._pool = pool
        self._client = client

    async def stop(self) -> None:
        """释放连接池与客户端。幂等 —— 重复调用不抛异常。

        释放顺序与 redis-py 的所有权约定一致：先关客户端，再断连接池。
        自身**不 catch 异常** —— 释放失败由 ``ResourceManager`` 的异常保护
        兜住（与 ``DatabaseResource.stop()`` 同口径）。
        """
        client, pool = self._client, self._pool
        self._client = None
        self._pool = None
        if client is not None:
            await client.aclose()
        if pool is not None:
            await pool.disconnect()

    @property
    def configured(self) -> bool:
        """是否已启用（配置了连接串且客户端已建立）。"""
        return self._client is not None

    @property
    def client(self) -> Redis:
        """原生异步 Redis 客户端。

        **不做任何包装**（Spec D5）—— 拿到的是 ``redis.asyncio.Redis`` 本体，
        未来接 Pub/Sub / 限流 / Stream 时不必推翻现有接口。

        未启用时抛错 —— 调用方应先看 :attr:`configured`。
        """
        if self._client is None:
            raise RuntimeError("Redis 客户端不可用：未配置 EA_REDIS_URL")
        return self._client

    async def ping(self) -> bool:
        """一次 ``PING``，返回是否成功。

        未来的运维检查与业务前置校验共用这一个入口 —— 不必各写一套。

        :raises RuntimeError: Redis 未启用。
        """
        return bool(await self.client.ping())


__all__ = ["RedisResource"]
