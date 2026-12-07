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

**失败判定的来源** —— 本套件**自持**一份失败用例集合
（``FAILED_TESTS``），并在**本地包装**失败钩子，把同一个失败**同时**
写进本套件与数据库套件的集合。

**为什么不直接 import 数据库套件的钩子** —— 同名钩子会**互相覆盖**
（后一个导入的赢），只剩一边生效；正确做法是**在本地定义一个包装钩子**，
显式写进**两个**失败集合 —— 与
``tests/integration/lifecycle/conftest.py`` 同一套做法
（那边还有一条**静态守卫**盯着这个写法）。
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
from ..database import conftest as _数据库夹具
from ..database.conftest import (  # noqa: F401 —— 作为夹具在此重新导出
    admin_connection,
    admin_target_guard,
    create_database,
    initialized_database,
    psql_binary,
)
from ..database.orm_fixtures import (  # noqa: F401 —— 作为夹具在此重新导出
    standalone_session_factory,
)

#: 用例级拓扑名的固定前缀 —— 只有带此前缀的队列才允许被本套件删除。
命名前缀 = "ea.test"

#: 失败用例集合 —— **本套件自持**（与数据库套件的那份是**两个对象**）。
#:
#: **为什么各自一份** —— 一边清空会连带清掉另一边（两边看的是**不同的
#: 隔离域**：本套件的队列拓扑 vs 数据库套件的临时库）。
FAILED_TESTS: set[str] = set()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):  # type: ignore[no-untyped-def]
    """把失败用例记进**两边**的失败集合 —— 队列拓扑与临时库都被保留。

    **setup 与 call 两个阶段都记**：只在 ``call`` 阶段记录时，夹具自身
    抛错（setup 失败）会让用例被计为「通过清理路径」，现场被静默清理
    （测试规范 §11.2）。

    teardown 阶段不记：那时夹具的清理逻辑已经执行完毕，补记无意义。

    **两侧都写**（而不是只写一边）：RabbitMQ 拓扑与 PostgreSQL 临时库是
    **两套独立的隔离域**，各自的夹具只看**自己**的失败集合。
    """
    report = yield
    if report.when in ("setup", "call") and report.failed:
        FAILED_TESTS.add(item.nodeid)
        _数据库夹具.FAILED_TESTS.add(item.nodeid)
    return report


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


#: 因失败而被保留下来、未自动删除的用例级拓扑。
#:
#: **失败现场绝不自动删除**（测试规范 §11.2）—— 队列里残留的消息
#: 是排查「为什么没被执行」的唯一证据。
保留拓扑: list[测试拓扑] = []


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    """会话结束时汇总被保留的拓扑与清理方式。

    **显式委托数据库套件的收尾** —— 两个套件共用同一批夹具，
    各自的保留现场都要打印；数据库套件的收尾内部有幂等保护，
    重复调用不会重复输出。
    """
    _数据库夹具.pytest_sessionfinish(session, exitstatus)
    if not 保留拓扑:
        return
    reporter = session.config.pluginmanager.getplugin("terminalreporter")
    if reporter is None:
        return
    reporter.write_sep("=", "保留的 RabbitMQ 测试现场")
    for 拓扑项 in 保留拓扑:
        reporter.write_line(f"  - {拓扑项.queue}（交换机 {拓扑项.exchange}）")
        for 命令 in _清理命令(拓扑项):
            reporter.write_line(f"      {命令}")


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
    request: pytest.FixtureRequest,
) -> AsyncIterator[None]:
    """用例结束**显式删除**队列与交换机 —— 不依赖「重启即清空」。

    **失败即保留** —— 用例失败（含 setup 阶段失败）时**不删**拓扑，
    并打印**脱敏**清理命令：残留队列里的消息是排查「为什么没被执行」
    的唯一证据（测试规范 §11.2）。

    :param rabbitmq_resource: RabbitMQ 资源。
    :param 拓扑: 用例级拓扑命名。
    :param request: pytest 请求对象（用于取用例 nodeid）。
    """
    try:
        yield
    finally:
        if request.node.nodeid in FAILED_TESTS:
            # **失败即保留** —— 现场不删，只登记清理方式。
            _打印保留现场(拓扑)
        else:
            async with rabbitmq_resource.channel_scope() as channel:
                for 名字 in (拓扑.queue, 拓扑.dead_letter_queue):
                    # **清理失败不抛** —— 清理是「尽力而为」；失败时留下的
                    # 残骸由 Broker 的容器销毁兜底（tmpfs）。
                    with contextlib.suppress(Exception):
                        await channel.delete_queue(名字)
                for 名字 in (拓扑.exchange, 拓扑.dead_letter_exchange):
                    with contextlib.suppress(Exception):
                        await channel.delete_exchange(名字)


def _清理命令(拓扑: 测试拓扑) -> list[str]:
    """给出被保留拓扑的**脱敏**清理命令。

    **口令不出现在命令里** —— 清理命令会进终端 / CI 日志；
    容器内的 ``rabbitmqctl`` 不需要口令，``rabbitmqadmin`` 从**容器环境变量**
    取（``$RABBITMQ_DEFAULT_USER`` / ``$RABBITMQ_DEFAULT_PASS``）。

    **队列不存在时报错属正常** —— ``rabbitmqctl delete_queue`` 没有
    「不存在也算成功」的开关（用例在拓扑声明之前就失败时属这种情况）。

    :param 拓扑: 用例级拓扑命名。
    :return: 可直接粘贴执行的命令列表。
    """
    编排 = "docker compose -f deploy/compose/compose.test.yaml exec -T rabbitmq-test"
    return [
        f"{编排} rabbitmqctl delete_queue {拓扑.queue}",
        f"{编排} rabbitmqctl delete_queue {拓扑.dead_letter_queue}",
        f"{编排} sh -c 'rabbitmqadmin -u \"$RABBITMQ_DEFAULT_USER\" "
        f"-p \"$RABBITMQ_DEFAULT_PASS\" delete exchange name={拓扑.exchange}'",
        f"{编排} sh -c 'rabbitmqadmin -u \"$RABBITMQ_DEFAULT_USER\" "
        f"-p \"$RABBITMQ_DEFAULT_PASS\" delete exchange name={拓扑.dead_letter_exchange}'",
    ]


def _打印保留现场(拓扑: 测试拓扑) -> None:
    """打印被保留的拓扑与**脱敏**清理命令。

    同时登记到 :data:`保留拓扑` —— 由 ``pytest_sessionfinish``
    在会话结束时汇总输出（夹具里的 ``print()`` 会被 pytest 捕获，
    不保证被看到）。
    """
    print(f"保留的 RabbitMQ 拓扑: {拓扑.queue}（交换机 {拓扑.exchange}）")
    for 命令 in _清理命令(拓扑):
        print(f"  清理命令: {命令}")
    保留拓扑.append(拓扑)
