"""Task 服务的单元测试（Phase 2.0e · EA-2E0-T04 · 规格 §7）。

**测什么** —— 只测**编排语义**，不连数据库：

1. **正常路径** —— 落一条 user 消息 + 建 Task；
2. **幂等命中** —— **不落第二条** user 消息、返回**同一个** ``task_id``；
3. **会话不可见** → 404 语义；
4. **无已发布快照** → 503 语义，``details.reason`` 正确；
5. **落库形态** —— ``metadata`` 只进 ``input_payload``；
   user 消息的 ``run_id`` 为 ``None``。

**数据库行为**（外键、唯一约束、``seq`` 分配、事务原子性）由
``tests/integration/api/test_task_endpoint.py`` 的真库用例覆盖。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    ResourceNotFoundError,
)
from enterprise_agent.application.config.repository import ConfigSnapshotRecord
from enterprise_agent.application.iam.identity import AuthenticatedIdentity
from enterprise_agent.application.services.task_service import TaskService
from enterprise_agent.runtime.task.models import TaskStatus

pytestmark = pytest.mark.unit

#: 「未提供」哨兵 —— 与「显式传 ``None``」区分开。
_缺省 = object()

#: 固定的租户 / 用户标识 —— 必须是合法 UUID。
租户ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
用户ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


# --------------------------------------------------------------------------------------
# 替身
# --------------------------------------------------------------------------------------


class 假事务:
    """假的事务上下文 —— 进入产出 ``None``，退出不吞异常。"""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class 假会话:
    """假的 ``AsyncSession`` —— 只提供 ``begin()``。"""

    def begin(self) -> 假事务:
        return 假事务()


class 假会话上下文:
    """假的会话上下文管理器。"""

    async def __aenter__(self) -> 假会话:
        return 假会话()

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class 假会话工厂:
    """假的会话工厂 —— 每次调用产出一个假会话。"""

    def __init__(self) -> None:
        self.调用次数 = 0

    def __call__(self) -> 假会话上下文:
        self.调用次数 += 1
        return 假会话上下文()


class 假身份提供方:
    """假的身份提供方。"""

    def __init__(self, 身份: AuthenticatedIdentity) -> None:
        self._身份 = 身份

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        del bearer_token
        return self._身份


class 假任务编排器:
    """假的 Task 编排器 —— 记录调用；``既有任务`` 非空时模拟幂等命中。"""

    def __init__(self, *, 既有任务: Any = None) -> None:
        self.既有任务 = 既有任务
        self.调用参数: list[dict[str, Any]] = []

    async def create_task(self, session: Any, **kwargs: Any) -> Any:
        """记录一次创建；预设了既有任务时返回它（幂等命中）。"""
        del session
        self.调用参数.append(kwargs)
        if self.既有任务 is not None:
            return self.既有任务
        return _任务记录(
            id=uuid.uuid4(),
            tenant_id=kwargs["tenant_id"],
            session_id=kwargs["session_id"],
            status=TaskStatus.QUEUED.value,
        )


class 假消息编排器:
    """假的消息编排器 —— 记录追加；``既有消息`` 模拟「已经有 user 消息」。"""

    def __init__(self, *, 既有消息: list[Any] | None = None) -> None:
        self.既有消息 = 既有消息 if 既有消息 is not None else []
        self.追加: list[dict[str, Any]] = []

    async def append_message(self, session: Any, **kwargs: Any) -> Any:
        """记录一次追加。"""
        del session
        self.追加.append(kwargs)
        return _消息记录(len(self.追加))

    async def list_messages(self, session: Any, session_id: uuid.UUID) -> list[Any]:
        """返回预设的既有消息。"""
        del session, session_id
        return list(self.既有消息)


class 假会话编排器:
    """假的会话编排器 —— ``可见会话`` 为 ``None`` 时模拟不可见。"""

    def __init__(self, *, 可见会话: Any = _缺省) -> None:
        self.可见会话 = _会话记录() if 可见会话 is _缺省 else 可见会话
        self.查找参数: list[dict[str, Any]] = []

    async def find_visible(self, session: Any, **kwargs: Any) -> Any:
        """记录一次查找并返回预设结果。"""
        del session
        self.查找参数.append(kwargs)
        return self.可见会话


class 假配置仓储:
    """假的配置快照仓储 —— ``快照`` 为 ``None`` 时模拟「未发布」。"""

    def __init__(self, *, 快照: Any = _缺省) -> None:
        self.快照 = _快照记录() if 快照 is _缺省 else 快照
        self.调用参数: list[dict[str, Any]] = []

    async def find_published_for_tenant(self, session: Any, tenant_id: uuid.UUID) -> Any:
        """记录一次查找并返回预设结果。"""
        del session
        self.调用参数.append({"tenant_id": tenant_id})
        return self.快照


class _会话记录:
    """假的会话记录。"""

    id = uuid.uuid4()


def _快照记录() -> ConfigSnapshotRecord:
    """构造一份**真的**配置快照值对象。"""
    return ConfigSnapshotRecord(
        id=uuid.uuid4(),
        tenant_id=租户ID,
        config_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        config_version=1,
        content_hash="a" * 64,
    )


class _任务记录:
    """假的 Task 记录。"""

    def __init__(
        self,
        *,
        id: uuid.UUID,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        status: str,
    ) -> None:
        self.id = id
        self.tenant_id = tenant_id
        self.session_id = session_id
        self.status = status


class _消息记录:
    """假的消息记录。"""

    def __init__(self, seq: int) -> None:
        self.seq = seq
        self.task_id: uuid.UUID | None = None
        self.role = "user"


def _装配(
    *,
    既有任务: Any = None,
    既有消息: list[Any] | None = None,
    可见会话: Any = _缺省,
    快照: Any = _缺省,
) -> tuple[TaskService, dict[str, Any]]:
    """装配服务与它的替身。"""
    身份 = AuthenticatedIdentity(tenant_id=str(租户ID), user_id=str(用户ID))
    任务编排器 = 假任务编排器(既有任务=既有任务)
    消息编排器 = 假消息编排器(既有消息=既有消息)
    会话编排器 = 假会话编排器(可见会话=可见会话)
    配置仓储 = 假配置仓储(快照=快照)

    服务 = TaskService(
        session_factory=假会话工厂(),  # type: ignore[arg-type]
        identity_provider=假身份提供方(身份),  # type: ignore[arg-type]
        tasks=任务编排器,  # type: ignore[arg-type]
        messages=消息编排器,  # type: ignore[arg-type]
        sessions=会话编排器,  # type: ignore[arg-type]
        configs=配置仓储,  # type: ignore[arg-type]
    )
    return 服务, {
        "tasks": 任务编排器,
        "messages": 消息编排器,
        "sessions": 会话编排器,
        "configs": 配置仓储,
    }


# --------------------------------------------------------------------------------------
# 正常路径
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_正常路径落一条user消息并建Task() -> None:
    """正常路径 → 落一条 user 消息 + 建 Task。"""
    服务, 替身 = _装配()

    结果 = await 服务.create_task(
        bearer_token="token",
        session_id=uuid.uuid4(),
        query="查一下付款记录",
    )

    assert len(替身["tasks"].调用参数) == 1
    assert len(替身["messages"].追加) == 1
    assert 结果.status == TaskStatus.QUEUED.value
    assert 结果.task_id == 替身["messages"].追加[0]["task_id"]


@pytest.mark.asyncio
async def test_user消息带task_id且run_id为空() -> None:
    """user 消息带 ``task_id``，``run_id`` 为 ``None``（Run 尚未创建）。"""
    服务, 替身 = _装配()

    await 服务.create_task(
        bearer_token="token",
        session_id=uuid.uuid4(),
        query="查一下付款记录",
    )

    追加 = 替身["messages"].追加[0]
    assert 追加["role"] == "user"
    assert 追加["content"] == "查一下付款记录"
    assert 追加["task_id"] is not None
    assert 追加["run_id"] is None


@pytest.mark.asyncio
async def test_metadata只进input_payload不进消息元数据() -> None:
    """``metadata`` 只进 ``input_payload`` —— **不**进消息的 ``message_metadata``。

    同一份数据落两处会带来「改了一处忘了另一处」的漂移。
    """
    服务, 替身 = _装配()

    await 服务.create_task(
        bearer_token="token",
        session_id=uuid.uuid4(),
        query="查一下付款记录",
        metadata={"source": "web"},
    )

    载荷 = 替身["tasks"].调用参数[0]["input_payload"]
    assert 载荷 == {"query": "查一下付款记录", "metadata": {"source": "web"}}
    追加 = 替身["messages"].追加[0]
    assert "message_metadata" not in 追加
    assert 追加.get("message_metadata") is None


@pytest.mark.asyncio
async def test_幂等键以字符串下传() -> None:
    """幂等键**以字符串**下传给 Runtime（``None`` 时不参与去重）。"""
    服务, 替身 = _装配()
    键 = uuid.uuid4()

    await 服务.create_task(
        bearer_token="token",
        session_id=uuid.uuid4(),
        query="查一下付款记录",
        idempotency_key=键,
    )

    assert 替身["tasks"].调用参数[0]["idempotency_key"] == str(键)


# --------------------------------------------------------------------------------------
# 幂等命中
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_幂等命中不落第二条user消息() -> None:
    """幂等命中 → **不落第二条** user 消息、返回**同一个** ``task_id``。"""
    既有任务 = _任务记录(
        id=uuid.uuid4(),
        tenant_id=租户ID,
        session_id=uuid.uuid4(),
        status=TaskStatus.SUCCEEDED.value,
    )
    既有消息 = [_消息记录(1)]
    既有消息[0].task_id = 既有任务.id
    既有消息[0].role = "user"

    服务, 替身 = _装配(既有任务=既有任务, 既有消息=既有消息)

    结果 = await 服务.create_task(
        bearer_token="token",
        session_id=既有任务.session_id,
        query="查一下付款记录",
        idempotency_key=uuid.uuid4(),
    )

    assert 替身["messages"].追加 == []
    assert 结果.task_id == 既有任务.id
    assert 结果.status == TaskStatus.SUCCEEDED.value


# --------------------------------------------------------------------------------------
# 错误路径
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_会话不可见抛404语义() -> None:
    """会话不存在 / 不可见 → :class:`ResourceNotFoundError`（**404**）。"""
    服务, 替身 = _装配(可见会话=None)

    with pytest.raises(ResourceNotFoundError):
        await 服务.create_task(
            bearer_token="token",
            session_id=uuid.uuid4(),
            query="查一下付款记录",
        )

    assert 替身["tasks"].调用参数 == []
    assert 替身["messages"].追加 == []


@pytest.mark.asyncio
async def test_无快照抛503语义且reason正确() -> None:
    """本租户无已发布快照 → :class:`DependencyUnavailableError`（**503**）。"""
    服务, 替身 = _装配(快照=None)

    with pytest.raises(DependencyUnavailableError) as 捕获:
        await 服务.create_task(
            bearer_token="token",
            session_id=uuid.uuid4(),
            query="查一下付款记录",
        )

    assert 捕获.value.details == {"reason": "config_snapshot_not_published"}
    assert 捕获.value.status_code == 503
    assert 替身["tasks"].调用参数 == []


@pytest.mark.asyncio
async def test_快照id进Task的config_snapshot_id() -> None:
    """Task 的 ``config_snapshot_id`` 取的是**解析出的那条快照**。"""
    服务, 替身 = _装配()

    await 服务.create_task(
        bearer_token="token",
        session_id=uuid.uuid4(),
        query="查一下付款记录",
    )

    快照 = 替身["configs"].快照
    assert isinstance(快照, ConfigSnapshotRecord)
    assert 替身["tasks"].调用参数[0]["config_snapshot_id"] == 快照.id


# --------------------------------------------------------------------------------------
# 身份
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_身份来自服务端解析而非请求() -> None:
    """Task 的租户与用户**取自身份**，不取自任何请求字段。"""
    服务, 替身 = _装配()

    await 服务.create_task(
        bearer_token="token",
        session_id=uuid.uuid4(),
        query="查一下付款记录",
    )

    参数 = 替身["tasks"].调用参数[0]
    assert 参数["tenant_id"] == 租户ID
    assert 参数["user_id"] == 用户ID
    assert 替身["sessions"].查找参数[0]["tenant_id"] == 租户ID
    assert 替身["configs"].调用参数[0]["tenant_id"] == 租户ID
