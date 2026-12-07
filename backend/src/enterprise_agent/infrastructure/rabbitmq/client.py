"""RabbitMQ URL 解析与连接创建（Infrastructure Layer）。

（Phase 2.0b · 切片 B · EA-2B0-T02）

**职责边界**：本模块只负责「怎么连」—— URL 拆解、连接参数组装、
连接创建。**不含任何业务语义**：不声明拓扑、不发布、不消费
（那些在 :mod:`enterprise_agent.infrastructure.rabbitmq.resource`）。

**为什么不用 ``connect_robust(url)`` 直接传整条连接串**：那样整条 URL
（含明文口令）会被存进连接对象的 ``__repr__`` 上下文里 ——
一次 ``logger.debug("conn=%s", conn)`` 就能把口令写进日志
（``CLAUDE.md`` §4 红线 11 / 14，与 Redis 侧同构，见 ADR-0024 D5-5）。
显式拆解后口令只作为 ``password`` 字段存在，URL 也只留在
``Settings`` 的 ``SecretStr`` 里。

**与 Redis 侧同构的两条纪律**：

* **拒绝 query 字符串** —— 连接参数一律用独立的 ``EA_RABBITMQ_*`` 配置项
  表达；静默忽略 query 会让运维写 ``?heartbeat=5`` 却被无声地丢掉；
* **端点对象的 ``repr`` 脱敏** —— 口令以 ``***`` 占位。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from aio_pika import connect_robust
from aio_pika.abc import AbstractRobustConnection

if TYPE_CHECKING:
    from enterprise_agent.infrastructure.config.settings import Settings

#: ``EA_RABBITMQ_URL`` 允许的协议前缀。
ALLOWED_RABBITMQ_SCHEMES = frozenset({"amqp", "amqps"})

#: 未显式指定端口时的默认端口（AMQP / AMQPS）。
DEFAULT_RABBITMQ_PORT = 5672
DEFAULT_RABBITMQ_TLS_PORT = 5671

#: 未显式指定 vhost 时的默认值（AMQP 的默认 vhost 就是 ``/``）。
DEFAULT_VIRTUAL_HOST = "/"


class RabbitMQConfigurationError(ValueError):
    """RabbitMQ 连接配置非法。

    属于**配置错误**（进程级），不是运行期错误 —— 连接串写错时应当在
    启动阶段就暴露，而不是等到第一条消息投递时才炸。
    """


@dataclass(frozen=True)
class RabbitMQEndpoint:
    """从 ``EA_RABBITMQ_URL`` 拆出的连接端点。

    **口令只以本字段存在** —— 端点对象不会携带原始连接串。

    **口令不参与 ``repr()``**：本对象的 repr 可能被写进日志与异常上下文，
    若带上明文口令即违反 ``CLAUDE.md`` §4 红线 11 / 14。
    """

    host: str
    port: int
    virtual_host: str
    username: str | None
    password: str | None
    tls: bool

    def __repr__(self) -> str:
        """返回**不含明文凭据**的表示。"""
        return (
            f"RabbitMQEndpoint(host={self.host!r}, port={self.port!r}, "
            f"virtual_host={self.virtual_host!r}, "
            f"username={'***' if self.username else None!r}, "
            f"password={'***' if self.password else None!r}, tls={self.tls!r})"
        )


def parse_rabbitmq_url(url: str) -> RabbitMQEndpoint:
    """把 ``EA_RABBITMQ_URL`` 拆成连接端点。

    支持的形态：``amqp://[:用户[:口令]@]host[:port][/vhost]`` 与 ``amqps://``
    （TLS）。用户名与口令做百分号解码（``%40`` → ``@``）。

    **vhost 的取法**：URL 路径段即 vhost —— 路径为空取 ``/``；
    ``%2f`` 解码后也是 ``/``（AMQP 用 ``//`` 表示根 vhost，
    在 URL 里必须编码成 ``%2f``）。

    **带 query 字符串的连接串一律拒绝**：本工程把连接参数表达为独立的
    ``EA_RABBITMQ_*`` 配置项，URL 的 query 段**不被支持**。
    静默忽略 query 是最坏的一种处理 —— 运维写 ``?heartbeat=5`` 会被无声地
    连上默认心跳。宁可启动期直接拒绝。

    :param url: 原始连接串。
    :raises RabbitMQConfigurationError: 协议 / 主机 / 端口 / vhost / query 非法。
    """
    raw = url.strip()
    if not raw:
        raise RabbitMQConfigurationError("EA_RABBITMQ_URL 为空")

    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise RabbitMQConfigurationError(
            f"EA_RABBITMQ_URL 不是合法的连接串: {exc}"
        ) from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_RABBITMQ_SCHEMES:
        raise RabbitMQConfigurationError(
            f"EA_RABBITMQ_URL 只支持 amqp / amqps 协议，收到: {scheme or '（空）'}"
        )
    if parts.query:
        # **明确拒绝，而不是静默忽略** —— 静默降级会把配置错误变成
        # 运行期的怪异行为（连到错误的 vhost / 用了错的心跳）。
        #
        # **错误文本不回显 query 内容** —— query 里可能夹带凭据
        # （``?password=...``），回显即泄露。
        raise RabbitMQConfigurationError(
            "EA_RABBITMQ_URL 不支持 query 参数 —— "
            "连接参数一律用独立的 EA_RABBITMQ_* 配置项表达"
            "（请删除连接串中的 ?... 部分）"
        )

    host = parts.hostname
    if not host:
        raise RabbitMQConfigurationError("EA_RABBITMQ_URL 缺少主机名")

    tls = scheme == "amqps"
    port = _parse_port(parts.port, tls=tls)

    return RabbitMQEndpoint(
        host=host,
        port=port,
        virtual_host=_parse_virtual_host(parts.path),
        username=unquote(parts.username) if parts.username else None,
        password=unquote(parts.password) if parts.password else None,
        tls=tls,
    )


def _parse_port(port: int | None, *, tls: bool) -> int:
    """把端口解析成端口号。

    ``urlsplit`` 的 ``.port`` 属性在端口越界 / 非数字时抛 ``ValueError``，
    错误文本是 CPython 的通用措辞（"Port out of range 0-65535"），
    排障时看不出是哪个连接串的问题 —— 这里换成**点名配置项**的措辞。

    :param port: ``urlsplit`` 解析出的端口；``None`` 表示未指定。
    :param tls: 是否为 ``amqps``（决定默认端口）。
    :raises RabbitMQConfigurationError: 端口越界。
    """
    if port is None:
        return DEFAULT_RABBITMQ_TLS_PORT if tls else DEFAULT_RABBITMQ_PORT
    if not 1 <= port <= 65535:
        raise RabbitMQConfigurationError(
            f"EA_RABBITMQ_URL 端口超出 1..65535: {port}"
        )
    return port


def _parse_virtual_host(path: str) -> str:
    """从 URL 路径解析 vhost。

    :param path: URL 的 path 部分。
    :return: vhost 名（默认 ``/``）。
    """
    text = path.strip("/")
    if not text:
        return DEFAULT_VIRTUAL_HOST
    return unquote(text)


async def connect_rabbitmq(
    endpoint: RabbitMQEndpoint,
    *,
    heartbeat: int,
    timeout: float,
) -> AbstractRobustConnection:
    """按端点建立**鲁棒连接**（断线自动重连）。

    **用鲁棒连接而不是普通连接**：Broker 重启是常态（发布 / 升级），
    普通连接在断线后**不会自己恢复** —— 消费者会静默地不再收消息，
    而生产端仍以为自己在正常投递。鲁棒连接会重建连接并恢复通道。

    :param endpoint: 连接端点。
    :param heartbeat: AMQP 心跳间隔（秒）。
    :param timeout: 建连超时（秒）。
    :return: 已建立的连接。
    """
    return await connect_robust(
        host=endpoint.host,
        port=endpoint.port,
        login=endpoint.username or "",
        password=endpoint.password or "",
        virtualhost=endpoint.virtual_host,
        ssl=endpoint.tls,
        timeout=timeout,
        heartbeat=heartbeat,
    )


def create_connection_kwargs(settings: Settings) -> dict[str, object]:
    """把进程配置里的 RabbitMQ 参数整理成**连接参数**。

    **只在这里组装连接参数** —— 资源、Worker、投递器都从这里取，
    避免同一参数在两处各写一份默认值。

    :param settings: 进程配置。
    :return: 建连参数（不含主机 / 端口 / 凭据 —— 那些来自 URL）。
    """
    return {
        "heartbeat": settings.rabbitmq_heartbeat_seconds,
        "timeout": settings.rabbitmq_publish_timeout_seconds,
    }


__all__ = [
    "ALLOWED_RABBITMQ_SCHEMES",
    "DEFAULT_RABBITMQ_PORT",
    "DEFAULT_RABBITMQ_TLS_PORT",
    "DEFAULT_VIRTUAL_HOST",
    "AbstractRobustConnection",
    "RabbitMQConfigurationError",
    "RabbitMQEndpoint",
    "connect_rabbitmq",
    "create_connection_kwargs",
    "parse_rabbitmq_url",
]
