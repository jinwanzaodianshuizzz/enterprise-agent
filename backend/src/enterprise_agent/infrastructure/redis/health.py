"""Redis 依赖探测实现（Infrastructure Layer · 规格 §6.3）。

**复用已有客户端**（验收 A16）：直接调用
:meth:`~enterprise_agent.infrastructure.redis.resource.RedisResource.ping`
—— **不新建客户端、不新建连接池**。Redis 访问始终收口在基础设施层
（ADR-0024 D5-5），本模块是这条纪律在健康检查上的延续。

**只读**（规格 §6.1）：``PING`` 是 Redis 官方的存活语义，不读写任何键。

**可选依赖**（critical=False）：Redis 在基线 §13.4 的定位是
缓存 / Pub/Sub / 限流 / 协调，**不是事实来源**，生产环境不强制配置 ——
因此探测失败**不阻断就绪**，结果落在响应的 ``optional`` 分区。

**超时边界在探测实现内部**（规格 §6.1 / §6.3，票面 T06 §5）：
由 :func:`~enterprise_agent.infrastructure.health.execution.execute_probe`
用 ``asyncio.timeout()`` 包裹**整次探测**。
"""

from __future__ import annotations

from redis.exceptions import AuthenticationError
from redis.exceptions import TimeoutError as RedisTimeoutError

from enterprise_agent.infrastructure.health.contracts import (
    ProbeReason,
    ProbeResult,
    classify_reason,
)
from enterprise_agent.infrastructure.health.execution import (
    execute_probe,
    skipped_result_if_unavailable,
)
from enterprise_agent.infrastructure.redis.resource import RedisResource


def _classify_redis_error(error: BaseException) -> ProbeReason:
    """把 redis-py 的异常归一化为共享原因枚举。

    **主路径按异常类型判定**（异常链 + 错误码），**兜底层才看消息文本**：

    * ``AuthenticationError`` —— 口令错误 / 权限不足；
    * ``redis.exceptions.TimeoutError`` —— **不是**内置 ``TimeoutError``，
      通用规则按类型判不出来，必须在这里补。

    其余情形走通用规则（异常链 + 错误码 + 封闭签名表）。
    """
    if isinstance(error, AuthenticationError):
        return ProbeReason.AUTHENTICATION_FAILED
    if isinstance(error, RedisTimeoutError):
        return ProbeReason.TIMEOUT
    return classify_reason(error)


class RedisProbe:
    """Redis 探测 —— 复用 ``RedisResource.ping()``。"""

    def __init__(self, resource: RedisResource, *, timeout_seconds: float) -> None:
        """构造探测。

        :param resource: 已建立的 Redis 资源（提供客户端）。
        :param timeout_seconds: 单次探测的超时边界（秒）——
            来自 ``EA_HEALTH_PROBE_TIMEOUT_SECONDS``（规格 §6.1）。
        """
        self._resource = resource
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        """依赖标识 —— 与资源 ``name`` 对齐。"""
        return "redis"

    @property
    def critical(self) -> bool:
        """Redis 是**可选依赖** —— 探测失败不影响就绪。"""
        return False

    async def check(self) -> ProbeResult:
        """执行一次 ``PING``。

        **未启用返回 ``skipped``** —— 未配置连接串是部署形态，不是故障。
        失败日志由**判定内核统一记录**（规格 §8.4）—— 本模块不重复记日志。
        """
        skipped = skipped_result_if_unavailable(
            configured=self._resource.configured,
            state=self._resource.state,
        )
        if skipped is not None:
            return skipped

        async def _run_ping() -> None:
            await self._resource.ping()

        return await execute_probe(
            self._timeout_seconds,
            _run_ping,
            classifier=_classify_redis_error,
        )


__all__ = ["RedisProbe"]
