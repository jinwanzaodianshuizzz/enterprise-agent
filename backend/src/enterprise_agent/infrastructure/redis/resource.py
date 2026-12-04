"""Redis 资源（Infrastructure Layer）。

（Phase 0.5D-01 · EA-05D01-T04 · Issue #31）

**与 ``DatabaseResource`` 完全同构**（Spec D4）：连接池的生命周期必须挂在
进程的 lifespan 上 —— 进程启动时建客户端，进程退出时释放。放进业务模块里
「谁用谁建」会造成连接泄漏或重复建池。

本类**显式实现**基础设施层的 ``ManagedResource`` 协议（``start`` / ``stop``）
（Phase 0.6-01 · EA-0601-T01 · Issue #63）。

**契约为什么下沉到基础设施层**：契约的**定义方与实现方同层** ——
实现方 ``import`` 并实现协议，不再靠「方法签名碰巧一致」的鸭子类型契合。
契约定义在 Application 层时，基础设施层**不得**导入它
（``CLAUDE.md`` §3 的依赖方向），协议在代码层面没有任何强制力；
下沉到基础设施层既不产生反向依赖，又让协议变更由 mypy 与运行期
检查共同守护（规格 §3.1）。

**未启用时不产生任何 Redis 对象**（Spec D4）：未配置 ``EA_REDIS_URL`` 时
``start()`` 直接返回 —— 不建池、不建客户端、不报错。开发与单元测试环境
因此不需要 Redis 即可启动。

**Redis 不可用不得让 API 进程起不来** —— 惰性连接 + 未启用可容忍，
这两条共同构成「基础设施故障不被放大成接入层故障」的保证。
"""

from __future__ import annotations

import logging

from redis.asyncio import Redis

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceState
from enterprise_agent.infrastructure.redaction import redact_connection_url
from enterprise_agent.infrastructure.redis.client import (
    RedactedConnectionPool,
    create_redis_client,
)

logger = logging.getLogger(__name__)


class RedisResource(ManagedResource):
    """Redis 连接池与客户端资源。

    * ``start()`` —— 建立连接池与客户端。**不建立连接**：
      redis-py 的连接池是惰性的，首次执行命令时才真正连库
      （Spec D3：Redis 故障不在启动阶段被放大成接入层故障）。
      **幂等** —— 已建立客户端时直接返回，不重复建池。
    * ``stop()`` —— 先 ``client.aclose()`` 再 ``pool.disconnect()``。
      必须幂等。

    **不要把客户端对象写进日志**：redis-py 的 ``Redis.__repr__`` 内嵌
    连接池的 ``repr()``。本工程用的连接池是 :class:`RedactedConnectionPool`
    —— 口令以 ``***`` 占位，不泄露明文；即便如此，仍建议用
    :meth:`redacted_url` 与 :attr:`configured` 取诊断信息。
    """

    def __init__(self, settings: Settings) -> None:
        """构造资源。

        :param settings: 进程配置。
        """
        self._settings = settings
        self._pool: RedactedConnectionPool | None = None
        self._client: Redis | None = None
        #: 资源状态 —— 三态：未启用 / 已启用 / 已释放（规格 §3.3）。
        self._state = ResourceState.DISABLED

    @property
    def name(self) -> str:
        """资源标识 —— 用于就绪报告与诊断。"""
        return "redis"

    @property
    def state(self) -> ResourceState:
        """资源状态 —— **内存态查询，不触发任何远端 IO**（规格 §3.3）。"""
        return self._state

    async def start(self) -> None:
        """建立连接池与客户端。

        未配置 ``EA_REDIS_URL`` 时**保持未启用状态**（不建池、不报错）——
        开发与单元测试环境因此不需要 Redis 即可启动。
        与数据库资源的差别是**有意的**：Redis 不是事实来源，生产环境
        也不强制配置（基线 §13.4 / Spec D2）。

        **幂等**：已经建立了客户端时**直接返回**，不重复建池 ——
        否则旧的池与客户端会被孤立，既不 ``aclose()`` 也不
        ``disconnect()``，池里已建立的连接就此泄漏。
        ``stop()`` 之后可以再次 ``start()``（判据是「当前有没有客户端」，
        而不是「历史上启没启过」）。

        **失败不留半初始化状态**：池与客户端**都创建成功后**才写入
        内部引用；创建过程抛错时状态保持「未启用」，
        等价于「从未建立」。
        """
        if self._settings.redis_url is None:
            return
        if self._client is not None:
            return
        pool, client = create_redis_client(self._settings)
        self._pool = pool
        self._client = client
        self._state = ResourceState.ACTIVE

    async def stop(self) -> None:
        """释放连接池与客户端。

        **幂等**：重复调用不抛异常 —— 首次调用后即把内部引用置空，
        后续调用是空操作。

        释放顺序与 redis-py 的所有权约定一致：先关客户端，再断连接池。
        ``client.aclose()`` 抛错时**仍会**执行 ``pool.disconnect()``
        —— 否则连接池里的连接会泄漏。

        **两段释放都失败时，抛的是 ``aclose()`` 的那个异常** ——
        连接池的断开失败只记日志。理由：``finally`` 里抛出的异常会
        **替换** try 块的异常（原异常只剩 ``__context__``），
        于是排障看到的会是清理期的噪音，而不是真正的失败原因。

        释放失败**不被吞掉**，由 ``ResourceManager`` 的异常保护兜住
        （与 ``DatabaseResource.stop()`` 同口径，规格 §3.5）。
        """
        client, pool = self._client, self._pool
        self._client = None
        self._pool = None
        if client is None and pool is None:
            # 从未建立过 → 状态保持「未启用」，释放是空操作。
            return
        self._state = ResourceState.RELEASED
        try:
            if client is not None:
                await client.aclose()
        except BaseException:
            # 客户端关闭失败 —— 仍要断开连接池（否则连接泄漏），
            # 但**不能让连接池的异常顶掉真正的失败原因**。
            try:
                if pool is not None:
                    await pool.disconnect()
            except Exception:
                logger.exception("Redis 连接池断开失败（已忽略，原始异常优先向上抛）")
            raise
        else:
            if pool is not None:
                await pool.disconnect()

    def redacted_url(self) -> str | None:
        """返回**脱敏后的连接串**（口令以 ``***`` 代替），未配置时返回 ``None``。

        诊断与日志用的安全出口 —— 与
        :meth:`enterprise_agent.infrastructure.database.resource.DatabaseResource.redacted_url`
        同口径。**不要** ``repr(client)`` 取连接信息：redis-py 的
        ``Redis`` / ``ConnectionPool`` 的 ``repr()`` 含**明文口令**。
        """
        raw = self._settings.redis_url
        if raw is None:
            return None
        return redact_connection_url(raw.get_secret_value())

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
            raise RuntimeError(self._unavailable_reason())
        return self._client

    def _unavailable_reason(self) -> str:
        """返回客户端不可用的**准确原因**。

        「未配置」与「已释放」是**不同的状态** —— 错误文案必须说清是哪一种，
        否则排障时会把「资源被停掉」误判成「没配 Redis」。
        """
        if self._state is ResourceState.RELEASED:
            return "Redis 客户端不可用：资源已释放（stop() 已调用）"
        return "Redis 客户端不可用：未配置 EA_REDIS_URL"

    async def ping(self) -> bool:
        """一次 ``PING``，返回是否成功。

        未来的运维检查与业务前置校验共用这一个入口 —— 不必各写一套。

        :raises RuntimeError: Redis 未启用。
        """
        return bool(await self.client.ping())


__all__ = ["RedisResource"]
