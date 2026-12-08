"""Maintenance Worker 拓扑与恢复请求投递的集成测试
（Phase 2.0d · 切片 D · EA-2D0-T09）。

覆盖（**真实 RabbitMQ**）：

1. **拓扑声明** —— 维护队列 + 死信队列 + 与事件交换机的绑定；**声明幂等**；
2. **路由** —— 恢复请求（``task.recovery``）**进**维护队列；
   派发事件（``task.created``）**不进**维护队列（两者靠路由键分流）；
3. **交换机复用** —— 维护队列与派发队列**共用**同一个事件交换机。

真实 Broker，**不 mock**。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from pydantic import SecretStr

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource

from ... import settings as 测试设置
from ..rabbitmq.conftest import 测试拓扑

pytestmark = [pytest.mark.integration]


@pytest.fixture(scope="session")
def rabbitmq_url() -> str:
    """测试用 RabbitMQ 连接串（**独立测试实例**）。"""
    return 测试设置.test_rabbitmq_url()


@pytest.fixture
def 维护拓扑() -> 测试拓扑:
    """用例级维护拓扑命名 —— 逐用例唯一。"""
    return 测试拓扑.新建()


@pytest.fixture
def maintenance_settings(rabbitmq_url: str, 维护拓扑: 测试拓扑) -> Settings:
    """指向**独立测试实例**、且拓扑唯一的进程配置。"""
    return Settings(
        environment=测试设置.TEST_ENVIRONMENT,
        rabbitmq_url=SecretStr(rabbitmq_url),
        rabbitmq_exchange=维护拓扑.exchange,
        rabbitmq_queue=维护拓扑.queue,
        rabbitmq_dead_letter_exchange=维护拓扑.dead_letter_exchange,
        rabbitmq_dead_letter_queue=维护拓扑.dead_letter_queue,
        maintenance_queue=f"{维护拓扑.queue}.maintenance",
        maintenance_dead_letter_queue=f"{维护拓扑.dead_letter_queue}.maintenance",
        rabbitmq_prefetch=4,
    )


@pytest_asyncio.fixture
async def rabbitmq_resource(
    maintenance_settings: Settings,
) -> AsyncIterator[RabbitMQResource]:
    """RabbitMQ 资源（**进程级连接**）—— 用例结束即释放。"""
    resource = RabbitMQResource(maintenance_settings)
    await resource.start()
    try:
        yield resource
    finally:
        await resource.stop()


@pytest_asyncio.fixture
async def 声明拓扑(
    rabbitmq_resource: RabbitMQResource, maintenance_settings: Settings
) -> AsyncIterator[None]:
    """声明维护拓扑**与**派发侧绑定（后者用于对照「两者靠路由键分流」）。

    **为什么也声明派发侧绑定** —— 派发事件（``task.created``）若**无人绑定**
    就是**不可路由**，适配器会**直接抛错**（不可路由即失败）。
    本套件要对照的是「派发事件**不**进维护队列」，前提是它**能**被路由。
    """
    from apps.maintenance_worker.topology import declare_maintenance_topology

    async with rabbitmq_resource.channel_scope() as channel:
        await declare_maintenance_topology(channel, maintenance_settings)
        # **派发侧** —— 声明队列 + 绑定（既有 Agent Worker 拓扑）。
        await channel.declare_queue(maintenance_settings.rabbitmq_queue)
        await channel.bind(
            queue=maintenance_settings.rabbitmq_queue,
            exchange=maintenance_settings.rabbitmq_exchange,
            routing_key="task.created",
        )
    yield


@pytest.mark.asyncio
async def test_维护拓扑声明幂等(
    rabbitmq_resource: RabbitMQResource, maintenance_settings: Settings
) -> None:
    """声明**幂等** —— 重复声明不报错。"""
    from apps.maintenance_worker.topology import declare_maintenance_topology

    async with rabbitmq_resource.channel_scope() as channel:
        await declare_maintenance_topology(channel, maintenance_settings)
        await declare_maintenance_topology(channel, maintenance_settings)


@pytest.mark.asyncio
async def test_恢复请求进维护队列(
    rabbitmq_resource: RabbitMQResource,
    maintenance_settings: Settings,
    声明拓扑: None,
) -> None:
    """恢复请求（``task.recovery``）**进**维护队列。"""
    from apps.agent_worker.messaging import RabbitMQMessagePort

    port = RabbitMQMessagePort(
        channel=await rabbitmq_resource.open_channel(),
        exchange=maintenance_settings.rabbitmq_exchange,
    )
    await port.publish(
        "task.recovery",
        '{"message_version":1}',
        message_type="TASK_RECOVERY_REQUESTED",
    )

    async with rabbitmq_resource.channel_scope() as channel:
        await channel.passive_declare_queue(maintenance_settings.maintenance_queue)
        深度 = await channel.queue_message_count(maintenance_settings.maintenance_queue)

    assert 深度 == 1, "恢复请求没进维护队列"


@pytest.mark.asyncio
async def test_派发事件不进维护队列(
    rabbitmq_resource: RabbitMQResource,
    maintenance_settings: Settings,
    声明拓扑: None,
) -> None:
    """派发事件（``task.created``）**不进**维护队列 —— 两者靠路由键分流。"""
    from apps.agent_worker.messaging import RabbitMQMessagePort

    port = RabbitMQMessagePort(
        channel=await rabbitmq_resource.open_channel(),
        exchange=maintenance_settings.rabbitmq_exchange,
    )
    await port.publish(
        "task.created",
        '{"message_version":1}',
        message_type="TASK_CREATED",
    )

    async with rabbitmq_resource.channel_scope() as channel:
        await channel.passive_declare_queue(maintenance_settings.maintenance_queue)
        深度 = await channel.queue_message_count(maintenance_settings.maintenance_queue)

    assert 深度 == 0, "派发事件进了维护队列"


@pytest.mark.asyncio
async def test_维护队列与派发队列共用交换机(
    rabbitmq_resource: RabbitMQResource,
    maintenance_settings: Settings,
    声明拓扑: None,
) -> None:
    """**交换机复用** —— 同一份事件流靠路由键分流，不分裂成两条路径。

    派发事件走既有绑定；恢复请求走维护队列的绑定 —— 两者**同一个交换机**。
    """
    from apps.agent_worker.messaging import RabbitMQMessagePort

    port = RabbitMQMessagePort(
        channel=await rabbitmq_resource.open_channel(),
        exchange=maintenance_settings.rabbitmq_exchange,
    )
    await port.publish(
        "task.created",
        '{"message_version":1}',
        message_type="TASK_CREATED",
    )

    async with rabbitmq_resource.channel_scope() as channel:
        await channel.passive_declare_queue(maintenance_settings.rabbitmq_queue)
        派发深度 = await channel.queue_message_count(maintenance_settings.rabbitmq_queue)
        await channel.passive_declare_queue(maintenance_settings.maintenance_queue)
        维护深度 = await channel.queue_message_count(maintenance_settings.maintenance_queue)

    assert 派发深度 == 1, "派发事件没进派发队列"
    assert 维护深度 == 0, "派发事件进了维护队列"
