"""Outbox 投递器的单元测试（Phase 2.0b · 切片 B · EA-2B0-T05）。

覆盖票面要求的行为：

1. **投递成功** → 标记 ``PUBLISHED``；
2. **投递失败** → 标记 ``FAILED``（``publish_attempt + 1`` 由仓储负责）
   且**不重抛** —— **一条失败不拖垮整批**；
3. **实现体零事务控制调用**（AST 断言）—— 事务边界由注入的会话作用域划定；
4. **零 ``aio_pika`` import**（AST 断言）。

**仓储与端口都是假的** —— 本文件测**投递器的编排逻辑**，不碰数据库、
不碰 Broker。

**本文件**不**验证锁语义** —— ``FOR UPDATE SKIP LOCKED`` 的行锁、
``SKIP LOCKED`` 的「跳过而非等待」、两个投递器的真并发抢占，
全部由**真实 PostgreSQL** 承担
（``tests/integration/database/test_outbox_publisher.py``）。
假仓储只保证「编排逻辑被正确调用」。
"""

from __future__ import annotations

import ast
import asyncio
import json
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.messaging.outbox_publisher import (
    OutboxPublisher,
    OutboxRetryPolicy,
    PublishOutcome,
)
from enterprise_agent.runtime.outbox.repository import OutboxEventRecord
from enterprise_agent.runtime.ports.messaging_port import MessagePort

from .._support.messaging_fakes import FakeMessagePort

pytestmark = [pytest.mark.unit]

#: 被测模块的源码路径。
模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "messaging"
    / "outbox_publisher.py"
)

#: **假会话** —— 假仓储根本不碰数据库，单元层不引入数据库依赖。
_假会话 = cast(AsyncSession, object())


# --------------------------------------------------------------------------------------
# 假件
# --------------------------------------------------------------------------------------


class _假仓储:
    """假的 Outbox 仓储 —— 记录抢占与标记。

    :param 事件们: 待投递事件。
    :param 重复: 为 ``True`` 时**每次**抢占都返回同一批（用于测轮询节奏）；
        为 ``False`` 时**一次性**返回，之后返回空。
    """

    def __init__(
        self, 事件们: list[OutboxEventRecord], *, 重复: bool = False
    ) -> None:
        self._事件们 = 事件们
        self._重复 = 重复
        self.抢占次数 = 0
        self.已发布: list[tuple[uuid.UUID, datetime]] = []
        self.已失败: list[tuple[uuid.UUID, str]] = []
        self.已重试: list[tuple[uuid.UUID, str, datetime]] = []

    async def claim_pending(
        self, session: AsyncSession, *, limit: int = 100
    ) -> list[OutboxEventRecord]:
        """返回待投递事件（``重复=False`` 时**一次性** —— 第二次调用返回空）。"""
        # **让出一次控制权** —— 真实的数据库往返一定会让出；
        # 假件不让出的话，一个纯 await 的投递循环会把事件循环**饿死**
        # （别的协程永远排不上队），轮询类用例就变成死循环。
        await asyncio.sleep(0)
        self.抢占次数 += 1
        事件们 = self._事件们[:limit]
        if not self._重复:
            self._事件们 = []
        return 事件们

    async def mark_published(
        self, session: AsyncSession, event_id: uuid.UUID, *, published_at: datetime
    ) -> bool:
        """记录一次「已发布」标记。"""
        self.已发布.append((event_id, published_at))
        return True

    async def mark_retry(
        self,
        session: AsyncSession,
        event_id: uuid.UUID,
        *,
        last_error: str,
        next_attempt_at: datetime,
    ) -> bool:
        """记录一次「可重试的失败」标记。"""
        self.已重试.append((event_id, last_error, next_attempt_at))
        return True

    async def mark_failed(
        self, session: AsyncSession, event_id: uuid.UUID, *, last_error: str
    ) -> bool:
        """记录一次「已达上限的失败」标记。"""
        self.已失败.append((event_id, last_error))
        return True


def _作用域(会话: AsyncSession) -> Callable[[], AbstractAsyncContextManager[AsyncSession]]:
    """造一个只产出**同一个会话**的作用域（**不开事务** —— 由调用方划界）。"""

    def _取() -> AbstractAsyncContextManager[AsyncSession]:
        return _固定作用域(会话)

    return _取


class _固定作用域(AbstractAsyncContextManager[AsyncSession]):
    """固定产出一个会话的异步上下文管理器。"""

    def __init__(self, 会话: AsyncSession) -> None:
        self._会话 = 会话

    async def __aenter__(self) -> AsyncSession:
        """产出会话。"""
        return self._会话

    async def __aexit__(self, *exc: object) -> None:
        """退出 —— **不提交、不回滚**（事务边界由真实的作用域负责）。"""
        return None


def _事件(
    *,
    标识: str = "标识",
    载荷: dict[str, Any] | str = '{"占位": true}',
    已投递次数: int = 0,
) -> OutboxEventRecord:
    """造一条 Outbox 事件记录。"""
    return OutboxEventRecord(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        aggregate_type="task",
        aggregate_id=uuid.uuid4(),
        event_type="TASK_CREATED",
        routing_key=f"task.created.{标识}",
        payload=载荷,
        idempotency_key=None,
        message_version=1,
        status="PENDING",
        publish_attempt=已投递次数,
        last_error=None,
        next_attempt_at=None,
        published_at=None,
        created_at=datetime.now(UTC),
    )


#: 默认退避策略 —— base 2 秒 / 封顶 300 秒 / 最多投递 10 次。
默认策略 = OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=10)


def _投递器(
    *,
    端口: FakeMessagePort,
    仓储: _假仓储,
    会话: AsyncSession,
    策略: OutboxRetryPolicy = 默认策略,
) -> OutboxPublisher:
    """造一个投递器（**假仓储 + 假端口 + 假作用域**）。"""
    return OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(会话),
        outbox=cast(Any, 仓储),
        poll_interval=0.01,
        retry_policy=策略,
    )


# --------------------------------------------------------------------------------------
# 投递
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_投递成功即标记已发布() -> None:
    """投递成功 → 标记 ``PUBLISHED``，且**不**标记失败。"""
    端口 = FakeMessagePort()
    仓储 = _假仓储([_事件()])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    结果 = await 投递器.publish_batch()

    assert 结果 == PublishOutcome(claimed=1, published=1, failed=0)
    assert len(仓储.已发布) == 1
    assert 仓储.已失败 == []


@pytest.mark.asyncio
async def test_投递失败标记可重试且不重抛() -> None:
    """投递失败 → 标记 ``RETRYING``，**异常不穿出** ``publish_batch``。

    **Phase 2.0d 语义变更** —— 原来失败即落 ``FAILED``（终态，一次抖动
    即永久丢失）；现在未达上限的失败落 ``RETRYING`` + 写入下次可领取时刻。
    """
    事件 = _事件(标识="会失败")
    端口 = FakeMessagePort(fail_key="会失败")
    仓储 = _假仓储([事件])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    结果 = await 投递器.publish_batch()

    assert 结果 == PublishOutcome(
        claimed=1, published=0, failed=1, retrying=1, exhausted=0
    )
    assert 仓储.已发布 == []
    assert 仓储.已失败 == []
    assert len(仓储.已重试) == 1
    assert 仓储.已重试[0][0] == 事件.id
    assert "模拟投递失败" in 仓储.已重试[0][1]


@pytest.mark.asyncio
async def test_一条失败不拖垮整批() -> None:
    """第一条投递失败 → **第二条仍被投递**。"""
    失败事件 = _事件(标识="会失败")
    成功事件 = _事件(标识="会成功")
    端口 = FakeMessagePort(fail_key="会失败")
    仓储 = _假仓储([失败事件, 成功事件])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    结果 = await 投递器.publish_batch()

    assert 结果 == PublishOutcome(
        claimed=2, published=1, failed=1, retrying=1, exhausted=0
    )
    assert len(端口.published) == 1
    assert 端口.published[0].routing_key == 成功事件.routing_key
    assert [标识 for 标识, _ in 仓储.已发布] == [成功事件.id]
    assert [标识 for 标识, _, _ in 仓储.已重试] == [失败事件.id]


@pytest.mark.asyncio
async def test_发布参数逐字对齐事件() -> None:
    """路由键取自事件；消息类型取 ``event_type``。"""
    事件 = _事件()
    端口 = FakeMessagePort()
    仓储 = _假仓储([事件])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    await 投递器.publish_batch()

    assert 端口.published[0].routing_key == 事件.routing_key
    assert 端口.published[0].message_type == 事件.event_type


@pytest.mark.asyncio
async def test_文本载荷原样投递() -> None:
    """``payload`` 是契约的序列化文本 → **原样**投递。"""
    载荷 = '{"message_version": 1}'
    端口 = FakeMessagePort()
    仓储 = _假仓储([_事件(载荷=载荷)])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    await 投递器.publish_batch()

    assert 端口.published[0].body == 载荷


@pytest.mark.asyncio
async def test_字典载荷序列化成合法_json() -> None:
    """``payload`` 是裸 dict → **序列化成合法 JSON**（不是 Python 字面量）。"""
    端口 = FakeMessagePort()
    仓储 = _假仓储([_事件(载荷={"任务": "T-1"})])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    await 投递器.publish_batch()

    assert json.loads(端口.published[0].body) == {"任务": "T-1"}


# --------------------------------------------------------------------------------------
# 构造期护栏
# --------------------------------------------------------------------------------------


def test_批次大小必须为正() -> None:
    """``batch_size`` 非法 → **构造期**即拒绝（不留到运行期）。"""
    with pytest.raises(ValueError):
        OutboxPublisher(
            port=cast(MessagePort, FakeMessagePort()),
            write_scope=_作用域(cast(AsyncSession, object())),
            retry_policy=默认策略,
            batch_size=0,
        )


def test_轮询间隔必须为正() -> None:
    """``poll_interval`` 非法 → **构造期**即拒绝。"""
    with pytest.raises(ValueError):
        OutboxPublisher(
            port=cast(MessagePort, FakeMessagePort()),
            write_scope=_作用域(cast(AsyncSession, object())),
            retry_policy=默认策略,
            poll_interval=0,
        )


# --------------------------------------------------------------------------------------
# 退避策略（Phase 2.0d · ADR-0045）
# --------------------------------------------------------------------------------------


def test_退避时长指数增长() -> None:
    """``base × 2^(已失败次数 - 1)`` —— 首次失败即 base，之后翻倍。"""
    策略 = OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=10)

    assert 策略.backoff_seconds(failed_attempts=1) == 2.0
    assert 策略.backoff_seconds(failed_attempts=2) == 4.0
    assert 策略.backoff_seconds(failed_attempts=3) == 8.0
    assert 策略.backoff_seconds(failed_attempts=4) == 16.0


def test_退避时长封顶() -> None:
    """指数增长**封顶**到 ``max`` —— 不无限增长。"""
    策略 = OutboxRetryPolicy(base_seconds=2.0, max_seconds=10.0, max_attempts=100)

    assert 策略.backoff_seconds(failed_attempts=6) == 10.0
    assert 策略.backoff_seconds(failed_attempts=50) == 10.0


def test_退避策略构造期校验() -> None:
    """非法策略在**构造期**就拒掉 —— 不留到运行期。"""
    with pytest.raises(ValueError):
        OutboxRetryPolicy(base_seconds=0.0, max_seconds=10.0, max_attempts=1)
    with pytest.raises(ValueError):
        OutboxRetryPolicy(base_seconds=1.0, max_seconds=0.0, max_attempts=1)
    with pytest.raises(ValueError):
        OutboxRetryPolicy(base_seconds=10.0, max_seconds=1.0, max_attempts=1)
    with pytest.raises(ValueError):
        OutboxRetryPolicy(base_seconds=1.0, max_seconds=10.0, max_attempts=0)


def test_退避次数不得小于一() -> None:
    """``failed_attempts`` 必须 ≥ 1 —— 「已失败 0 次」不是退避场景。"""
    策略 = OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=10)

    with pytest.raises(ValueError):
        策略.backoff_seconds(failed_attempts=0)


@pytest.mark.asyncio
async def test_投递失败未达上限即落重试() -> None:
    """失败且未达上限 ⇒ 标 ``RETRYING`` + 写入下次可领取时刻。

    **不落 ``FAILED``** —— 一次 MQ 抖动不该永久丢掉一个事件。
    """
    事件 = _事件(标识="会失败")
    端口 = FakeMessagePort(fail_key="会失败")
    仓储 = _假仓储([事件])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    结果 = await 投递器.publish_batch()

    assert 结果.failed == 1
    assert 结果.retrying == 1
    assert 结果.exhausted == 0
    assert 仓储.已失败 == []
    assert len(仓储.已重试) == 1
    标识, 错误, 下次时刻 = 仓储.已重试[0]
    assert 标识 == 事件.id
    assert "模拟投递失败" in 错误
    # 首次失败的退避 = base = 2 秒
    assert 下次时刻 > datetime.now(UTC)
    assert (下次时刻 - datetime.now(UTC)).total_seconds() <= 2.0


@pytest.mark.asyncio
async def test_投递失败达上限即落终态() -> None:
    """失败且已达上限 ⇒ 标 ``FAILED`` 终态，**不再**标 ``RETRYING``。"""
    事件 = _事件(标识="会失败", 已投递次数=9)  # 本次是第 10 次 ⇒ 达上限
    端口 = FakeMessagePort(fail_key="会失败")
    仓储 = _假仓储([事件])
    投递器 = _投递器(
        端口=端口,
        仓储=仓储,
        会话=_假会话,
        策略=OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=10),
    )

    结果 = await 投递器.publish_batch()

    assert 结果.failed == 1
    assert 结果.retrying == 0
    assert 结果.exhausted == 1
    assert len(仓储.已失败) == 1
    assert 仓储.已失败[0][0] == 事件.id
    assert 仓储.已重试 == []


@pytest.mark.asyncio
async def test_重试次数越多退避越久() -> None:
    """退避随**累计失败次数**增长 —— 第二次失败的退避 = 2 × base。"""
    事件 = _事件(标识="会失败", 已投递次数=1)  # 本次是第 2 次失败
    端口 = FakeMessagePort(fail_key="会失败")
    仓储 = _假仓储([事件])
    投递器 = _投递器(端口=端口, 仓储=仓储, 会话=_假会话)

    await 投递器.publish_batch()

    _, _, 下次时刻 = 仓储.已重试[0]
    间隔 = (下次时刻 - datetime.now(UTC)).total_seconds()
    assert 3.5 <= 间隔 <= 4.0  # base 2 秒 × 2^1


# --------------------------------------------------------------------------------------
# 源码级断言
# --------------------------------------------------------------------------------------


def _源码() -> str:
    """返回被测模块的源码。"""
    return 模块路径.read_text(encoding="utf-8")


def test_实现体零事务控制调用() -> None:
    """实现体**不调** ``begin`` / ``commit`` / ``rollback``。

    事务边界由**注入的会话作用域**划定 —— 与三个 Manager、
    Checkpoint Coordinator 同一纪律（规格 §8.2）。
    """
    违规: list[str] = []
    for 节点 in ast.walk(ast.parse(_源码())):
        if (
            isinstance(节点, ast.Call)
            and isinstance(节点.func, ast.Attribute)
            and 节点.func.attr in {"begin", "commit", "rollback", "begin_nested"}
        ):
            违规.append(f"{节点.func.attr}() @ line {节点.lineno}")

    assert 违规 == [], f"投递器实现体出现事务控制调用: {违规}"


def test_零_aio_pika_import() -> None:
    """``aio_pika`` 的合法归属只有 ``infrastructure/rabbitmq/``。"""
    包名: set[str] = set()
    for 节点 in ast.walk(ast.parse(_源码())):
        if isinstance(节点, ast.Import):
            包名.update(别名.name.split(".")[0] for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.level == 0 and 节点.module:
            包名.add(节点.module.split(".")[0])

    assert "aio_pika" not in 包名


def test_错误摘要脱敏连接串() -> None:
    """异常文本里的连接串 → **脱敏**后才落库（红线 11 / 14）。"""

    class _带口令的异常(Exception):
        def __str__(self) -> str:
            return "连接失败 amqp://user:明文口令@host:5672/vhost"

    from enterprise_agent.runtime.messaging.outbox_publisher import _error_summary

    摘要 = _error_summary(_带口令的异常())

    assert "明文口令" not in 摘要
    assert "amqp://" in 摘要


def test_错误摘要不截断() -> None:
    """异常文本**不截断** —— 截断会丢掉真正的根因。

    ``last_error`` 列是 ``text``（无长度上限），诊断信息宁可完整留着。
    """
    from enterprise_agent.runtime.messaging.outbox_publisher import _error_summary

    摘要 = _error_summary(RuntimeError("x" * 5000))

    assert len(摘要) > 5000


# --------------------------------------------------------------------------------------
# 轮询节奏
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_抢到事件时不在批次之间等待() -> None:
    """**抢到事件就立刻投下一批** —— 积压时每批之间插一个轮询间隔，
    投递吞吐会被 ``batch_size / poll_interval`` 死死限制住（规格 §8.2 的节奏）。

    轮询间隔被设成 **10 秒** —— 若实现每批都等，第二个批次根本来不及发生，
    用例必然超时失败。
    """
    停止 = asyncio.Event()
    端口 = FakeMessagePort()
    仓储 = _假仓储([_事件()], 重复=True)

    async def _第若干次发布后停() -> None:
        """等第二次发布发生即置停止信号。"""
        while len(端口.published) < 2:
            await asyncio.sleep(0)
        停止.set()

    投递器 = OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(_假会话),
        outbox=cast(Any, 仓储),
        poll_interval=10.0,
        retry_policy=默认策略,
    )

    await asyncio.wait_for(
        asyncio.gather(投递器.run(stop=停止), _第若干次发布后停()),
        timeout=5,
    )

    assert len(端口.published) >= 2


@pytest.mark.asyncio
async def test_没抢到事件时按间隔等待() -> None:
    """**队列空转时**才等待 —— 否则会把数据库问成永动机。"""
    停止 = asyncio.Event()
    仓储 = _假仓储([], 重复=True)

    投递器 = OutboxPublisher(
        port=cast(MessagePort, FakeMessagePort()),
        write_scope=_作用域(_假会话),
        outbox=cast(Any, 仓储),
        poll_interval=0.05,
        retry_policy=默认策略,
    )

    async def _稍后停止() -> None:
        """过一会儿置停止信号。"""
        await asyncio.sleep(0.2)
        停止.set()

    await asyncio.wait_for(
        asyncio.gather(投递器.run(stop=停止), _稍后停止()),
        timeout=5,
    )

    # 0.2 秒 / 0.05 秒 = 4 轮 —— 空转实现会问上成千上万次。
    assert 仓储.抢占次数 < 50
