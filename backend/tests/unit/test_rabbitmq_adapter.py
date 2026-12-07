"""RabbitMQ 基础设施适配器的单元测试
（Phase 2.0b · 切片 B · EA-2B0-T02）。

覆盖票面要求的三组断言：

1. **连接串解析** —— 端口 / vhost / 凭据 / 百分号解码 / query 拒绝；
2. **资源生命周期** —— 未配置时不建客户端、启动不失败；建连 → 释放 →
   **释放顺序 channel → connection**；释放幂等；
3. **凭据不外泄** —— 端点 repr、资源脱敏 URL、配置的可打印视图里
   都没有明文口令。

**真实 Broker 的往返（连接 / 发布 / 确认 / 消费）属集成测试** ——
需要 ``compose.test.yaml`` 的 ``rabbitmq-test`` 实例（T09 落地）。
本文件用**假连接**测生命周期，不 mock 数据库、不 mock 业务逻辑。
"""

from __future__ import annotations

import pytest

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.health.contracts import ProbeStatus
from enterprise_agent.infrastructure.lifecycle import ResourceState
from enterprise_agent.infrastructure.rabbitmq.client import (
    RabbitMQConfigurationError,
    parse_rabbitmq_url,
)
from enterprise_agent.infrastructure.rabbitmq.health import RabbitMQProbe
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource

pytestmark = [pytest.mark.unit, pytest.mark.contract]


# --------------------------------------------------------------------------------------
# 测试替身
# --------------------------------------------------------------------------------------


class 假通道:
    """假 Channel —— 只记录关闭顺序与初始化。"""

    def __init__(self, 记录: list[str], 名字: str) -> None:
        self._记录 = 记录
        self._名字 = 名字
        self.is_closed = False
        self.已初始化 = False

    async def initialize(self) -> None:
        """记录一次初始化 —— 鲁棒通道必须显式初始化才可用。"""
        self.已初始化 = True

    async def close(self) -> None:
        self.is_closed = True
        self._记录.append(self._名字)


class 假连接:
    """假连接 —— 记录 Channel 与连接的关闭顺序。"""

    def __init__(self) -> None:
        self.关闭记录: list[str] = []
        self._通道序号 = 0

    def channel(self, **kwargs: object) -> 假通道:
        """开一个假通道。"""
        self._通道序号 += 1
        return 假通道(self.关闭记录, f"channel-{self._通道序号}")

    async def close(self) -> None:
        self.关闭记录.append("connection")


def _配置(**覆盖: object) -> Settings:
    """造一份进程配置（可覆盖任意字段）。"""
    return Settings(**覆盖)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 连接串解析
# --------------------------------------------------------------------------------------


def test_解析默认端口与默认vhost() -> None:
    """未指定端口 → 5672；未指定路径 → vhost ``/``。"""
    端点 = parse_rabbitmq_url("amqp://127.0.0.1")

    assert 端点.host == "127.0.0.1"
    assert 端点.port == 5672
    assert 端点.virtual_host == "/"
    assert 端点.tls is False


def test_解析TLS默认端口() -> None:
    """``amqps`` → 5671 且标记 TLS。"""
    端点 = parse_rabbitmq_url("amqps://broker.internal")

    assert 端点.port == 5671
    assert 端点.tls is True


def test_解析显式端口与vhost() -> None:
    """显式端口与 vhost 路径段都被取到。"""
    端点 = parse_rabbitmq_url("amqp://broker.internal:5673/tenant-a")

    assert 端点.port == 5673
    assert 端点.virtual_host == "tenant-a"


def test_解析百分号编码的根vhost() -> None:
    """``%2f`` 解码后是根 vhost ``/``（AMQP 用 ``//`` 表示根）。"""
    端点 = parse_rabbitmq_url("amqp://broker.internal/%2f")

    assert 端点.virtual_host == "/"


def test_解析凭据并做百分号解码() -> None:
    """用户名与口令都做百分号解码。"""
    端点 = parse_rabbitmq_url("amqp://user%40corp:p%40ss@broker.internal")

    assert 端点.username == "user@corp"
    assert 端点.password == "p@ss"


def test_解析拒绝query参数() -> None:
    """query 段**明确拒绝** —— 连接参数一律用独立配置项表达。"""
    with pytest.raises(RabbitMQConfigurationError) as 异常:
        parse_rabbitmq_url("amqp://broker.internal?heartbeat=5")

    assert "query" in str(异常.value)


def test_解析拒绝非amqp协议() -> None:
    """只接受 ``amqp`` / ``amqps``。"""
    with pytest.raises(RabbitMQConfigurationError):
        parse_rabbitmq_url("http://broker.internal")


def test_解析拒绝缺主机名() -> None:
    """缺主机名 → 明确失败。"""
    with pytest.raises(RabbitMQConfigurationError):
        parse_rabbitmq_url("amqp://")


def test_解析拒绝空串() -> None:
    """空串 → 明确失败。"""
    with pytest.raises(RabbitMQConfigurationError):
        parse_rabbitmq_url("   ")


# --------------------------------------------------------------------------------------
# 凭据不外泄
# --------------------------------------------------------------------------------------


def test_端点repr不含明文口令() -> None:
    """端点的 repr 里口令以 ``***`` 占位。"""
    端点 = parse_rabbitmq_url("amqp://user:绝密口令@broker.internal")

    assert "绝密口令" not in repr(端点)
    assert "***" in repr(端点)


def test_资源脱敏URL不含明文口令() -> None:
    """资源的脱敏 URL 不含明文口令。"""
    资源 = RabbitMQResource(_配置(rabbitmq_url="amqp://user:绝密口令@broker.internal"))

    脱敏 = 资源.redacted_url()

    assert 脱敏 is not None
    assert "绝密口令" not in 脱敏


def test_未配置时脱敏URL为None() -> None:
    """未配置 → ``None``（不返回空串冒充「配了但没口令」）。"""
    资源 = RabbitMQResource(_配置())

    assert 资源.redacted_url() is None


# --------------------------------------------------------------------------------------
# 资源生命周期
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_未配置时启动不失败且保持未启用(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未配置 ``EA_RABBITMQ_URL`` → **不建客户端、启动不失败**。

    API 进程因此不需要 RabbitMQ 即可启动。
    """
    被调用 = []

    async def _假的连接(*args: object, **kwargs: object) -> 假连接:
        被调用.append(1)
        return 假连接()

    monkeypatch.setattr(
        "enterprise_agent.infrastructure.rabbitmq.resource.connect_rabbitmq",
        _假的连接,
    )

    资源 = RabbitMQResource(_配置())
    await 资源.start()

    assert 被调用 == []
    assert 资源.state is ResourceState.DISABLED
    assert 资源.configured is False


@pytest.mark.asyncio
async def test_启动建立连接且幂等(monkeypatch: pytest.MonkeyPatch) -> None:
    """已建立连接时重复 ``start()`` **不重复建连**。"""
    次数 = []

    async def _假的连接(*args: object, **kwargs: object) -> 假连接:
        次数.append(1)
        return 假连接()

    monkeypatch.setattr(
        "enterprise_agent.infrastructure.rabbitmq.resource.connect_rabbitmq",
        _假的连接,
    )

    资源 = RabbitMQResource(_配置(rabbitmq_url="amqp://broker.internal"))
    await 资源.start()
    await 资源.start()

    assert 次数 == [1]
    assert 资源.state is ResourceState.ACTIVE
    assert 资源.configured is True


@pytest.mark.asyncio
async def test_释放顺序是channel先于connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**先关 Channel 再关连接** —— 顺序反了会丢消息。"""
    连接 = 假连接()

    async def _假的连接(*args: object, **kwargs: object) -> 假连接:
        return 连接

    monkeypatch.setattr(
        "enterprise_agent.infrastructure.rabbitmq.resource.connect_rabbitmq",
        _假的连接,
    )

    资源 = RabbitMQResource(_配置(rabbitmq_url="amqp://broker.internal"))
    await 资源.start()
    await 资源.open_channel()
    await 资源.open_channel()

    await 资源.stop()

    assert 连接.关闭记录 == ["channel-2", "channel-1", "connection"]


@pytest.mark.asyncio
async def test_开通道会显式初始化(monkeypatch: pytest.MonkeyPatch) -> None:
    """开出的通道**必须已初始化** —— 否则第一次 await 会永远挂死。

    ``aio_pika`` 的**鲁棒通道**在连接建立**之后**创建时，「已恢复」标记
    不会被置位；不显式 ``initialize()``，``declare_exchange`` 之类的
    第一次 await 会**永远等下去**（实测挂死）。
    """
    连接 = 假连接()

    async def _假的连接(*args: object, **kwargs: object) -> 假连接:
        return 连接

    monkeypatch.setattr(
        "enterprise_agent.infrastructure.rabbitmq.resource.connect_rabbitmq",
        _假的连接,
    )

    资源 = RabbitMQResource(_配置(rabbitmq_url="amqp://broker.internal"))
    await 资源.start()
    句柄 = await 资源.open_channel()

    assert 句柄._channel.已初始化  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_释放幂等(monkeypatch: pytest.MonkeyPatch) -> None:
    """重复 ``stop()`` 不抛异常。"""
    连接 = 假连接()

    async def _假的连接(*args: object, **kwargs: object) -> 假连接:
        return 连接

    monkeypatch.setattr(
        "enterprise_agent.infrastructure.rabbitmq.resource.connect_rabbitmq",
        _假的连接,
    )

    资源 = RabbitMQResource(_配置(rabbitmq_url="amqp://broker.internal"))
    await 资源.start()
    await 资源.stop()
    await 资源.stop()

    assert 连接.关闭记录.count("connection") == 1
    assert 资源.state is ResourceState.RELEASED


@pytest.mark.asyncio
async def test_未启用时取连接抛错并说明原因() -> None:
    """未启用时取连接 → 抛错，且**说清是哪一种状态**。"""
    资源 = RabbitMQResource(_配置())

    with pytest.raises(RuntimeError) as 异常:
        _ = 资源.connection

    assert "EA_RABBITMQ_URL" in str(异常.value)


# --------------------------------------------------------------------------------------
# 健康探针
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_未启用时探针返回跳过() -> None:
    """未配置 → ``skipped``（部署形态，不是故障）。"""
    资源 = RabbitMQResource(_配置())
    探针 = RabbitMQProbe(资源, timeout_seconds=1.0)

    结果 = await 探针.check()

    assert 结果.status is ProbeStatus.SKIPPED


def test_探针是可选项() -> None:
    """RabbitMQ **不是事实来源** —— 探测失败不阻断就绪。"""
    资源 = RabbitMQResource(_配置())
    探针 = RabbitMQProbe(资源, timeout_seconds=1.0)

    assert 探针.critical is False
    assert 探针.name == "rabbitmq"


# --------------------------------------------------------------------------------------
# 配置项
# --------------------------------------------------------------------------------------


def test_默认配置项取值() -> None:
    """``EA_RABBITMQ_*`` 的默认值与规格 §12 一致。"""
    配置 = Settings()

    assert 配置.rabbitmq_exchange == "ea.events"
    assert 配置.rabbitmq_queue == "ea.agent.tasks"
    assert 配置.rabbitmq_dead_letter_exchange == "ea.events.dlx"
    assert 配置.rabbitmq_dead_letter_queue == "ea.agent.tasks.dlq"
    assert 配置.rabbitmq_prefetch == 1
    assert 配置.rabbitmq_publish_timeout_seconds == 10.0
    assert 配置.rabbitmq_heartbeat_seconds == 30


def test_非法连接串在配置期被拒绝() -> None:
    """连接串写错 → **配置期**就失败，不等到第一条消息。"""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(rabbitmq_url="http://broker.internal")
