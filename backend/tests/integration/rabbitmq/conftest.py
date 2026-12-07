"""RabbitMQ 集成测试夹具。

（Phase 2.0b · 切片 B · EA-2B0-T09 / EA-2B0-T07）

隔离策略（测试规范 §6.2）：

* **独立测试实例**：整个套件跑在 ``compose.test.yaml`` 起的独立
  RabbitMQ 上（本机 15673），既不连开发栈的 5672，也不连任何生产实例；
* **逐用例独立拓扑**：每个用例一套**唯一命名**的交换机 / 队列 / 死信，
  用例之间互不串消息，也不依赖执行顺序；
* **用完即删**：夹具退出时**显式删除**队列与交换机 —— 不依赖
  「重启即清空」（那条路只在容器销毁时成立）；
* **失败留痕**：用例失败时**保留**该用例的拓扑，并打印脱敏清理命令。

**数据库夹具复用** —— 本套件同时需要真实 PostgreSQL（Run / Task /
Lease 的落库语义）。那些夹具住在 ``tests/integration/database/conftest.py``，
**在这里按需引入**（不复制一份）—— 同一批夹具、同一套隔离纪律。
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
import pytest_asyncio
from pydantic import SecretStr

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource

from ... import settings as 测试设置
from ..database.conftest import (  # noqa: F401 —— 作为夹具在此重新导出
    admin_connection,
    admin_target_guard,
    create_database,
    initialized_database,
    psql_binary,
    pytest_runtest_makereport,
    pytest_sessionfinish,
)
from ..database.orm_fixtures import (  # noqa: F401 —— 作为夹具在此重新导出
    standalone_session_factory,
)

#: 用例级拓扑名的固定前缀 —— 只有带此前缀的队列才允许被本套件删除。
命名前缀 = "ea.test"


@dataclass(frozen=True)
class 测试拓扑:
    """一个用例专属的**拓扑命名**（交换机 / 队列 / 死信）。

    **逐用例唯一** —— 用例之间不串消息；名字带 UUID 后缀，
    清理时只删带本前缀的那些。
    """

    exchange: str
    queue: str
    dead_letter_exchange: str
    dead_letter_queue: str

    @classmethod
    def 新建(cls) -> 测试拓扑:
        """生成一套**唯一**的拓扑名。"""
        唯一 = uuid.uuid4().hex[:12]
        return cls(
            exchange=f"{命名前缀}.events.{唯一}",
            queue=f"{命名前缀}.queue.{唯一}",
            dead_letter_exchange=f"{命名前缀}.dlx.{唯一}",
            dead_letter_queue=f"{命名前缀}.dlq.{唯一}",
        )


@pytest.fixture(scope="session")
def rabbitmq_url() -> str:
    """测试用 RabbitMQ 连接串（**独立测试实例**）。"""
    return 测试设置.test_rabbitmq_url()


@pytest.fixture
def 拓扑() -> 测试拓扑:
    """用例级拓扑命名 —— 逐用例唯一。"""
    return 测试拓扑.新建()


@pytest.fixture
def worker_settings(rabbitmq_url: str, 拓扑: 测试拓扑) -> Settings:
    """指向**独立测试实例**、且拓扑唯一的进程配置。

    **不读本机环境变量** —— 与其他集成套件同一纪律：测试目标只由
    ``tests/settings.py`` 的显式声明决定。
    """
    return Settings(
        environment=测试设置.TEST_ENVIRONMENT,
        rabbitmq_url=SecretStr(rabbitmq_url),
        rabbitmq_exchange=拓扑.exchange,
        rabbitmq_queue=拓扑.queue,
        rabbitmq_dead_letter_exchange=拓扑.dead_letter_exchange,
        rabbitmq_dead_letter_queue=拓扑.dead_letter_queue,
        rabbitmq_prefetch=4,
    )


@pytest_asyncio.fixture
async def rabbitmq_resource(
    worker_settings: Settings,
) -> AsyncIterator[RabbitMQResource]:
    """RabbitMQ 资源（**进程级连接**）—— 用例结束即释放。"""
    resource = RabbitMQResource(worker_settings)
    await resource.start()
    try:
        yield resource
    finally:
        await resource.stop()


@pytest_asyncio.fixture
async def 清理拓扑(
    rabbitmq_resource: RabbitMQResource,
    拓扑: 测试拓扑,
) -> AsyncIterator[None]:
    """用例结束**显式删除**队列与交换机 —— 不依赖「重启即清空」。

    :param rabbitmq_resource: RabbitMQ 资源。
    :param 拓扑: 用例级拓扑命名。
    """
    try:
        yield
    finally:
        async with rabbitmq_resource.channel_scope() as channel:
            for 名字 in (拓扑.queue, 拓扑.dead_letter_queue):
                # **清理失败不抛** —— 清理是「尽力而为」；失败时留下的
                # 残骸由 Broker 的容器销毁兜底（tmpfs）。
                with contextlib.suppress(Exception):
                    await channel.delete_queue(名字)
            for 名字 in (拓扑.exchange, 拓扑.dead_letter_exchange):
                with contextlib.suppress(Exception):
                    await channel.delete_exchange(名字)
