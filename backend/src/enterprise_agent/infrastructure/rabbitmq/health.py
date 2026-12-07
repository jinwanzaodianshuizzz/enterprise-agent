"""RabbitMQ 依赖探测实现（Infrastructure Layer）。

（Phase 2.0b · 切片 B · EA-2B0-T02）

**复用已有连接**（契约硬要求）：探测**不新建连接** ——
做法是在**既有连接**上开一个通道，对已知队列做一次 **passive 声明**
（只问「队列在不在」，不会创建它）。

**为什么健康检查不新建连接**：新建连接意味着一次完整的 AMQP 握手
（TCP + SASL + 通道协商）。就绪探针是**高频**路径 —— 每次探测都新建
连接会在 Broker 上留下一堆短命连接，还可能把「连接数上限」打满，
让探测本身成为故障源。

**只读**：passive 声明不会创建队列、不会改动任何拓扑。

**可选依赖**（critical=False）：RabbitMQ **不是事实来源** ——
事实来源是 PostgreSQL 里的 ``outbox_event``（CLAUDE.md §4.13）。
Broker 不可用时事件仍会**持久地**留在 Outbox 表里等 Broker 恢复；
因此探测失败**不阻断就绪**，结果落在响应的 ``optional`` 分区。

**超时边界在探测实现内部**：由
:func:`~enterprise_agent.infrastructure.health.execution.execute_probe`
用 ``asyncio.timeout()`` 包裹**整次探测**。
"""

from __future__ import annotations

from aio_pika.exceptions import AMQPException, ChannelNotFoundEntity

from enterprise_agent.infrastructure.health.contracts import (
    ProbeReason,
    ProbeResult,
    ProbeStatus,
    classify_reason,
)
from enterprise_agent.infrastructure.health.execution import (
    execute_probe,
    is_probe_skipped,
)
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource


def _classify_rabbitmq_error(error: BaseException) -> ProbeReason:
    """把 aio-pika 的异常归一化为共享原因枚举。

    **主路径按异常类型判定**（异常链 + 错误码），**兜底层才看消息文本**：

    * ``ChannelNotFoundEntity`` —— 队列不存在（**拓扑未声明**或被删）；
      这不是「Broker 挂了」，归一化为「未就绪」；
    * ``AMQPException`` —— aio-pika 的异常基类，按通用规则继续判定。

    其余情形走通用规则（异常链 + 错误码 + 封闭签名表）。
    """
    if isinstance(error, ChannelNotFoundEntity):
        return ProbeReason.NOT_READY
    if isinstance(error, AMQPException):
        return classify_reason(error)
    return classify_reason(error)


class RabbitMQProbe:
    """RabbitMQ 探测 —— 复用 ``RabbitMQResource`` 的既有连接。"""

    def __init__(self, resource: RabbitMQResource, *, timeout_seconds: float) -> None:
        """构造探测。

        :param resource: 已建立的 RabbitMQ 资源（提供连接）。
        :param timeout_seconds: 单次探测的超时边界（秒）——
            来自 ``EA_HEALTH_PROBE_TIMEOUT_SECONDS``。
        """
        self._resource = resource
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        """依赖标识 —— 与资源 ``name`` 对齐。"""
        return "rabbitmq"

    @property
    def critical(self) -> bool:
        """RabbitMQ 是**可选依赖** —— 探测失败不影响就绪。

        事实来源是 PostgreSQL 的 Outbox 表（CLAUDE.md §4.13）：
        Broker 不可用时事件仍会持久地等着，恢复了再投。
        """
        return False

    async def check(self) -> ProbeResult:
        """执行一次 passive 声明探测。

        **未启用返回 ``skipped``** —— 未配置连接串是部署形态，不是故障。
        失败日志由**判定内核统一记录** —— 本模块不重复记日志。
        """
        if is_probe_skipped(
            configured=self._resource.configured,
            state=self._resource.state,
        ):
            return ProbeResult(status=ProbeStatus.SKIPPED)

        async def _run_probe() -> None:
            await self._resource.ping()

        return await execute_probe(
            self._timeout_seconds,
            _run_probe,
            classifier=_classify_rabbitmq_error,
        )


__all__ = ["RabbitMQProbe"]
