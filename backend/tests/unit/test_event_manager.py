"""Event Manager 的**单元行为测试**（Phase 2.0c · 切片 C · EA-2C0-T02）。

覆盖四组行为：

1. **入参闸门** —— 非法 ``event_type`` 被挡在写库之前（表里无新行）；
2. **序号单调** —— 同一 Task 内 ``seq`` 严格递增、无重复；
3. **提交先于通知** —— 先提交 PG、后发 Redis 通知；
4. **降级不阻断** —— 通知失败 / 未装配通知器时，事件**照落 PG**。

**不 mock 数据库** —— 单元层用**替身**（仓储与事务边界的同形对象），
落库的真实行为由集成层承担（``tests/integration/database/``）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from enterprise_agent.runtime.errors import EventTypeError
from enterprise_agent.runtime.event.manager import (
    PAYLOAD_MAX_BYTES,
    EventManager,
    event_channel,
)
from enterprise_agent.runtime.event.repository import EventRecord
from enterprise_agent.shared.exceptions import ResourceNotFoundError

pytestmark = pytest.mark.unit

#: 固定的「现在」—— 断言时不需要真的在意时间。
_创建时间 = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)


class _假事务上下文:
    """假的写事务上下文 —— 记录进入与提交。"""

    def __init__(self, 记录: list[str]) -> None:
        self._记录 = 记录

    async def __aenter__(self) -> _假会话:
        """进入事务。"""
        self._记录.append("begin")
        return _假会话(self._记录)

    async def __aexit__(self, exc_type: object, *exc_info: object) -> bool:
        """退出事务 —— 正常退出即「提交」。"""
        self._记录.append("commit" if exc_type is None else "rollback")
        return False


class _假会话:
    """假的 ``AsyncSession`` —— 只提供 ``begin()`` 与会话上下文的形状。"""

    def __init__(self, 记录: list[str]) -> None:
        self._记录 = 记录

    async def __aenter__(self) -> _假会话:
        """进入会话上下文。"""
        return self

    async def __aexit__(self, exc_type: object, *exc_info: object) -> bool:
        """退出会话上下文 —— 不吞异常。"""
        return False

    def begin(self) -> _假事务上下文:
        """开启事务。"""
        return _假事务上下文(self._记录)


class _假会话工厂:
    """假的 ``async_sessionmaker`` —— 每次调用产出一个假会话。"""

    def __init__(self, 记录: list[str]) -> None:
        self._记录 = 记录

    def __call__(self) -> _假会话:
        """产出一个假会话。"""
        return _假会话(self._记录)


class _假任务仓储:
    """假的 Task 仓储 —— 只提供 ``find_by_id``。"""

    def __init__(self, *, 存在: bool = True) -> None:
        self._存在 = 存在
        self.查找次数 = 0

    async def find_by_id(self, session: Any, task_id: uuid.UUID) -> Any:
        """返回一条假的 Task 记录。"""
        self.查找次数 += 1
        if not self._存在:
            return None
        return _假任务记录(tenant_id=uuid.uuid4(), session_id=uuid.uuid4())


class _假任务记录:
    """假的 Task 记录 —— 只带归属所需的两个字段。"""

    def __init__(self, *, tenant_id: uuid.UUID, session_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.session_id = session_id
        self.id = uuid.uuid4()


class _假事件仓储:
    """假的 Event 仓储 —— 记录追加调用，产出递增的 ``seq``。"""

    def __init__(self) -> None:
        self.追加调用: list[dict[str, Any]] = []
        self._下一个序号 = 1

    async def next_seq(self, session: Any, task_id: uuid.UUID) -> int:
        """产出下一个序号。"""
        seq = self._下一个序号
        self._下一个序号 += 1
        return seq

    async def append(self, session: Any, **kwargs: Any) -> EventRecord:
        """记录一次追加。"""
        self.追加调用.append(kwargs)
        return EventRecord(
            id=uuid.uuid4(),
            tenant_id=kwargs["tenant_id"],
            session_id=kwargs["session_id"],
            task_id=kwargs["task_id"],
            run_id=kwargs.get("run_id"),
            seq=kwargs["seq"],
            event_type=kwargs["event_type"],
            payload=kwargs.get("payload"),
            created_at=_创建时间,
        )


class _假通知器:
    """假的通知器 —— 记录调用序；可配置为「通知失败」。"""

    def __init__(self, *, 失败: bool = False) -> None:
        self.失败 = 失败
        self.调用: list[tuple[str, str]] = []

    async def publish(self, channel: str, message: str) -> None:
        """记录一次发布；配置为失败时抛错。"""
        self.调用.append((channel, message))
        if self.失败:
            raise RuntimeError("Redis 挂了")


def _装配(
    *, 通知器: Any = None, 任务存在: bool = True
) -> tuple[EventManager, _假事件仓储, list[str]]:
    """装配管理器与其替身。"""
    记录: list[str] = []
    事件仓储 = _假事件仓储()
    管理器 = EventManager(
        session_factory=_假会话工厂(记录),  # type: ignore[arg-type]
        events=事件仓储,  # type: ignore[arg-type]
        tasks=_假任务仓储(存在=任务存在),  # type: ignore[arg-type]
        notifier=通知器,
    )
    return 管理器, 事件仓储, 记录


@pytest.mark.asyncio
async def test_非法事件类型被挡在写库之前() -> None:
    """非法 ``event_type`` → 抛错，且**一条事件都没写**（验收 A2）。"""
    管理器, 事件仓储, _ = _装配()

    with pytest.raises(EventTypeError):
        await 管理器.publish(str(uuid.uuid4()), "NOT_A_REAL_TYPE", {})

    assert 事件仓储.追加调用 == [], "非法事件类型不该留下任何行"


@pytest.mark.asyncio
async def test_序号在任务内严格递增() -> None:
    """连发三条 → ``seq`` 严格递增、无重复（验收 A1）。"""
    管理器, 事件仓储, _ = _装配()
    任务 = str(uuid.uuid4())

    结果 = [await 管理器.publish(任务, "TASK_STARTED", {}) for _ in range(3)]

    assert [项.seq for 项 in 结果] == [1, 2, 3]
    assert [调用["seq"] for 调用 in 事件仓储.追加调用] == [1, 2, 3]


@pytest.mark.asyncio
async def test_先提交后通知() -> None:
    """**先提交 PG、后发 Redis 通知** —— 顺序不可颠倒（验收 A4）。"""
    通知器 = _假通知器()
    管理器, _, 记录 = _装配(通知器=通知器)

    await 管理器.publish(str(uuid.uuid4()), "TASK_STARTED", {})

    assert 记录.index("commit") < len(记录), "事务必须已提交"
    assert 通知器.调用, "通知必须已发出"
    assert 记录[-1] == "commit", f"通知不在提交之后：{记录}"


@pytest.mark.asyncio
async def test_通知失败不影响发布结果() -> None:
    """Redis 通知失败 → ``publish`` **照常返回**（验收 A21）。"""
    通知器 = _假通知器(失败=True)
    管理器, 事件仓储, _ = _装配(通知器=通知器)

    结果 = await 管理器.publish(str(uuid.uuid4()), "TASK_STARTED", {})

    assert 结果.seq == 1
    assert len(事件仓储.追加调用) == 1, "事件必须已经落库"


@pytest.mark.asyncio
async def test_未装配通知器时发布照常成功() -> None:
    """**Redis 未装配** → 通知逻辑整体跳过，事件仍落库（验收 A21）。"""
    管理器, 事件仓储, _ = _装配(通知器=None)

    结果 = await 管理器.publish(str(uuid.uuid4()), "TASK_STARTED", {})

    assert 结果.seq == 1
    assert len(事件仓储.追加调用) == 1


@pytest.mark.asyncio
async def test_载荷超限被截断且不抛错() -> None:
    """``payload`` 超 64 KB → **截断并记 warning**，不抛错（规格 D8）。"""
    管理器, 事件仓储, _ = _装配()
    巨大 = {"content": "x" * (PAYLOAD_MAX_BYTES * 2)}

    await 管理器.publish(str(uuid.uuid4()), "MESSAGE_COMPLETED", 巨大)

    载荷 = 事件仓储.追加调用[0]["payload"]
    assert len(str(载荷).encode("utf-8")) <= PAYLOAD_MAX_BYTES * 2
    assert len(载荷["content"]) < len(巨大["content"])


@pytest.mark.asyncio
async def test_任务不存在时明确失败() -> None:
    """``task_id`` 指向不存在的 Task → 明确失败，不落库。"""
    管理器, 事件仓储, _ = _装配(任务存在=False)

    with pytest.raises(ResourceNotFoundError):
        await 管理器.publish(str(uuid.uuid4()), "TASK_STARTED", {})

    assert 事件仓储.追加调用 == []


def test_频道名按任务派生() -> None:
    """频道名是 ``ea:events:task:{task_id}`` —— **代码常量，不进配置**。"""
    任务 = "1234"

    assert event_channel(任务) == "ea:events:task:1234"
