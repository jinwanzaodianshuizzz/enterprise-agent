"""会话服务的单元测试（Phase 1.2 · EA-1120-T05）。

**测什么** —— 不连数据库，只测**编排语义**：

1. **身份只解析一次** —— 令牌身份每次解析都要回查数据库；
2. **归属过滤** —— 只列当前身份可见的会话；
3. **发消息的落库顺序** —— user 消息**先**落库，执行**在事务之外**，
   assistant 消息**后**落库；
4. **失败也留痕** —— 执行失败时 user 消息**已落库**；
5. **身份标识必须是 UUID** —— 非 UUID 标识 ⇒ 拒绝（不静默写错租户）。

**数据库行为**（唯一约束、``seq`` 分配、外键）由
``tests/integration/database/`` 的真库用例覆盖。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    ResourceNotFoundError,
)
from enterprise_agent.application.iam.identity import AuthenticatedIdentity
from enterprise_agent.application.services.agent_service import AgentService
from enterprise_agent.application.services.session_service import SessionService
from enterprise_agent.harness.engine.errors import AgentValidationError
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.session.manager import SessionManager

pytestmark = pytest.mark.unit

#: 固定的租户 / 用户标识 —— 必须是合法 UUID（数据库列是 ``uuid``）。
租户ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
用户ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


class 假身份提供方:
    """假的身份提供方 —— 记录被解析了几次。"""

    def __init__(self, 身份: AuthenticatedIdentity) -> None:
        self._身份 = 身份
        self.解析次数 = 0

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        del bearer_token
        self.解析次数 += 1
        return self._身份


class 假执行服务:
    """假的 Agent 执行服务 —— 不碰引擎，只返回固定答复。"""

    def __init__(self, 答复: str = "答复", 失败: Exception | None = None) -> None:
        self.答复 = 答复
        self.失败 = 失败
        self.调用次数 = 0
        self.收到的身份: AuthenticatedIdentity | None = None

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        self.调用次数 += 1
        self.收到的身份 = kwargs.get("identity")
        if self.失败 is not None:
            raise self.失败
        return {
            "request_id": kwargs.get("request_id", ""),
            "answer": self.答复,
            "model": "fake-model",
            "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
        }


class 假会话管理器:
    """假的会话管理器 —— 记录调用，不碰数据库。"""

    def __init__(self) -> None:
        self.创建参数: list[dict[str, Any]] = []
        self.可见列表参数: list[dict[str, Any]] = []
        self.查找参数: list[dict[str, Any]] = []
        self.刷新调用: list[uuid.UUID] = []
        #: 默认**可见** —— 归属校验通过；置 ``None`` 模拟「不存在或无权看」。
        self.可见会话: Any = _会话记录()

    async def create_session(self, session: Any, **kwargs: Any) -> Any:
        del session
        self.创建参数.append(kwargs)
        return _会话记录()

    async def list_visible(self, session: Any, **kwargs: Any) -> list[Any]:
        del session
        self.可见列表参数.append(kwargs)
        return []

    async def count_visible(self, session: Any, **kwargs: Any) -> int:
        del session
        self.可见列表参数.append(kwargs)
        return 0

    async def find_visible(self, session: Any, **kwargs: Any) -> Any:
        del session
        self.查找参数.append(kwargs)
        return self.可见会话

    async def touch(self, session: Any, session_id: uuid.UUID) -> bool:
        del session
        self.刷新调用.append(session_id)
        return True


class 假消息管理器:
    """假的消息管理器 —— 记录追加顺序，不碰数据库。"""

    def __init__(self) -> None:
        self.追加: list[dict[str, Any]] = []

    async def append_message(self, session: Any, **kwargs: Any) -> Any:
        del session
        self.追加.append(kwargs)
        return _消息记录(len(self.追加))


class 假会话:
    """假的 ``AsyncSession`` —— 只提供 ``begin()`` 上下文管理器。"""

    def __init__(self) -> None:
        self.进入事务次数 = 0

    def begin(self) -> Any:
        self.进入事务次数 += 1
        return self

    async def __aenter__(self) -> 假会话:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class 假会话工厂:
    """假的会话工厂 —— 产出可用的会话与事务上下文。

    **不真的连数据库** —— 单元层只关心**调用顺序**，不关心事务语义。
    但**形状必须对**：``transaction()`` / ``read_session()`` 会调用
    工厂产出会话的 ``begin()`` 与上下文管理器协议。
    """

    def __init__(self) -> None:
        self.开启次数 = 0
        self.会话 = 假会话()

    def __call__(self) -> 假会话:
        self.开启次数 += 1
        return self.会话


class _会话记录:
    """假的会话记录。"""

    def __init__(self) -> None:
        self.id = uuid.UUID("33333333-3333-3333-3333-333333333333")
        self.thread_id = uuid.UUID("44444444-4444-4444-4444-444444444444")
        self.title = None
        self.created_at = _固定时间()
        self.updated_at = _固定时间()


class _消息记录:
    """假的消息记录。"""

    def __init__(self, 序号: int) -> None:
        self.id = uuid.UUID(f"5555555{序号}-5555-5555-5555-555555555555")
        self.role = "assistant"
        self.content = "答复"
        self.seq = 序号
        self.created_at = _固定时间()


class _固定时间:
    """固定的 ``datetime`` 替身（只需要能 ``isoformat``）。"""

    def isoformat(self) -> str:
        return "2026-12-06T00:00:00+00:00"


def _身份(
    tenant_id: str = str(租户ID), user_id: str = str(用户ID)
) -> AuthenticatedIdentity:
    return AuthenticatedIdentity(tenant_id=tenant_id, user_id=user_id)


def _服务(
    *,
    身份: AuthenticatedIdentity | None = None,
    执行: Any = None,
    会话管理器: Any = None,
    消息管理器: Any = None,
) -> tuple[SessionService, Any, Any, Any, Any]:
    """组装被测服务与它的四个协作者。"""
    身份提供方 = 假身份提供方(身份 if 身份 is not None else _身份())
    执行服务 = 执行 if 执行 is not None else 假执行服务()
    会话 = 会话管理器 if 会话管理器 is not None else 假会话管理器()
    消息 = 消息管理器 if 消息管理器 is not None else 假消息管理器()
    工厂 = 假会话工厂()

    服务 = SessionService(
        session_factory=工厂,  # type: ignore[arg-type]
        identity_provider=身份提供方,  # type: ignore[arg-type]
        agent_service=执行服务,  # type: ignore[arg-type]
        sessions=会话,  # type: ignore[arg-type]
        messages=消息,  # type: ignore[arg-type]
    )
    return 服务, 身份提供方, 执行服务, 会话, 消息


# --------------------------------------------------------------------------------------
# 身份
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_建会话时身份只解析一次() -> None:
    """**身份只解析一次** —— 令牌身份每次解析都要回查数据库。"""
    服务, 身份提供方, _, _会话, _ = _服务()

    await 服务.create_session(bearer_token="t")

    assert 身份提供方.解析次数 == 1


@pytest.mark.asyncio
async def test_建会话生成两个不同的UUID() -> None:
    """``id`` 与 ``thread_id`` 是**两个不同**的 UUID 值（ADR-0039 D1）。"""
    服务, _, _, 会话, _ = _服务()

    结果 = await 服务.create_session(bearer_token="t")

    assert 结果.session_id != 结果.thread_id
    # ``thread_id`` 由应用层显式生成，``id`` 由 ORM 生成 —— 两者取值不同。
    assert 会话.创建参数[0]["thread_id"] != 结果.session_id


@pytest.mark.asyncio
async def test_建会话把身份写入租户与创建者() -> None:
    """租户与创建者来自**服务端解析的身份** —— 不是客户端传的。"""
    服务, _, _, 会话, _ = _服务()

    await 服务.create_session(bearer_token="t")

    参数 = 会话.创建参数[0]
    assert 参数["tenant_id"] == 租户ID
    assert 参数["created_by"] == 用户ID


@pytest.mark.asyncio
async def test_身份标识不是UUID时拒绝() -> None:
    """身份标识不是合法 UUID ⇒ **503**，不静默写入错误的租户。"""
    服务, _, _, 会话, _ = _服务(身份=_身份(tenant_id="t-1"))

    with pytest.raises(DependencyUnavailableError):
        await 服务.create_session(bearer_token="t")

    assert 会话.创建参数 == []


# --------------------------------------------------------------------------------------
# 列会话
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_列会话按归属过滤() -> None:
    """列表按「租户 + 创建者」过滤 —— 只列当前身份可见的会话。"""
    服务, _, _, 会话, _ = _服务()

    _, 总数 = await 服务.list_sessions(bearer_token="t", limit=10, offset=0)

    参数 = 会话.可见列表参数[0]
    assert 参数["tenant_id"] == 租户ID
    assert 参数["user_id"] == 用户ID
    assert 参数["limit"] == 10
    assert 参数["offset"] == 0
    assert 总数 == 0


# --------------------------------------------------------------------------------------
# 发消息
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_发消息先落user消息再执行再落assistant消息() -> None:
    """落库顺序：**user → 执行 → assistant**（ADR-0039 D5）。"""
    服务, _, 执行, _会话, 消息 = _服务()

    结果 = await 服务.send_message(
        bearer_token="t",
        session_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
        content="你好",
        request_id="req-1",
    )

    assert len(消息.追加) == 2
    assert 消息.追加[0]["role"] == "user"
    assert 消息.追加[0]["content"] == "你好"
    assert 消息.追加[1]["role"] == "assistant"
    assert 消息.追加[1]["content"] == "答复"
    assert 执行.调用次数 == 1
    assert 结果.answer == "答复"
    # 返回的 message_id 是 **assistant 消息**的标识（不是 user 消息的）——
    # 假消息管理器按追加顺序编号，第二条（assistant）是 2 号。
    assert 结果.message_id == uuid.UUID("55555552-5555-5555-5555-555555555555")
    assert 结果.session_id == uuid.UUID("66666666-6666-6666-6666-666666666666")
    assert 结果.usage == {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3}


@pytest.mark.asyncio
async def test_执行时复用已解析的身份() -> None:
    """执行时**复用**已解析的身份 —— 不再解析一次。"""
    服务, 身份提供方, 执行, _, _ = _服务()

    await 服务.send_message(
        bearer_token="t",
        session_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
        content="你好",
        request_id="req-1",
    )

    assert 身份提供方.解析次数 == 1
    assert 执行.收到的身份 is not None
    assert 执行.收到的身份.tenant_id == str(租户ID)


@pytest.mark.asyncio
async def test_执行失败时user消息已落库() -> None:
    """执行失败 ⇒ user 消息**已落库**、assistant 消息**未落**（失败也留痕）。"""
    失败 = RuntimeError("模型不可用")
    服务, _, _, _, 消息 = _服务(执行=假执行服务(失败=失败))

    with pytest.raises(RuntimeError):
        await 服务.send_message(
            bearer_token="t",
            session_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
            content="你好",
            request_id="req-1",
        )

    assert len(消息.追加) == 1
    assert 消息.追加[0]["role"] == "user"


@pytest.mark.asyncio
async def test_发空白消息被拒且不落库() -> None:
    """空白内容 ⇒ **400**，且**不落库**（不写空消息）。"""
    服务, _, _, _, 消息 = _服务()

    with pytest.raises(AgentValidationError):
        await 服务.send_message(
            bearer_token="t",
            session_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
            content="   ",
            request_id="req-1",
        )

    assert 消息.追加 == []


@pytest.mark.asyncio
async def test_会话不可见时报404() -> None:
    """会话不存在或不属于当前身份 ⇒ **404**。"""
    服务, _, _, 会话, 消息 = _服务()
    会话.可见会话 = None

    with pytest.raises(ResourceNotFoundError):
        await 服务.send_message(
            bearer_token="t",
            session_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
            content="你好",
            request_id="req-1",
        )

    assert 消息.追加 == []


@pytest.mark.asyncio
async def test_发消息后刷新会话的updated_at() -> None:
    """追加消息后刷新会话 ``updated_at`` —— 会话列表按它倒序。"""
    服务, _, _, 会话, _ = _服务()
    会话标识 = uuid.UUID("66666666-6666-6666-6666-666666666666")

    await 服务.send_message(
        bearer_token="t",
        session_id=会话标识,
        content="你好",
        request_id="req-1",
    )

    assert 会话.刷新调用 == [会话标识, 会话标识]


@pytest.mark.asyncio
async def test_取消息历史校验会话可见() -> None:
    """取历史前**先校验归属** —— 不可见 ⇒ 404，不泄露消息。"""
    服务, _, _, 会话, _ = _服务()
    会话.可见会话 = None

    with pytest.raises(ResourceNotFoundError):
        await 服务.list_messages(
            bearer_token="t",
            session_id=uuid.UUID("66666666-6666-6666-6666-666666666666"),
        )


# --------------------------------------------------------------------------------------
# 装配与依赖方向
# --------------------------------------------------------------------------------------


def test_会话服务依赖方向正确() -> None:
    """会话服务**不依赖 Harness 的实现模块**之外的越界东西。

    **它可以**依赖 Harness（AgentEngine 在 Application 之下），
    但**不得**依赖 Runtime 的**内部实现**（绕过 Manager）——
    Runtime 的对外表面是 Manager。
    """
    源码 = (
        __import__("inspect")
        .getsource(SessionService)
    )

    assert "runtime.session.repository" not in 源码
    assert "runtime.message.repository" not in 源码


def test_真实Manager可作为默认依赖() -> None:
    """``sessions`` / ``messages`` 省略时**自建**真实 Manager（组合层可覆盖）。"""
    服务 = SessionService(
        session_factory=假会话工厂(),  # type: ignore[arg-type]
        identity_provider=假身份提供方(_身份()),  # type: ignore[arg-type]
        agent_service=假执行服务(),  # type: ignore[arg-type]
    )

    assert isinstance(服务._sessions, SessionManager)
    assert isinstance(服务._messages, MessageManager)


def test_AgentService支持复用已解析的身份() -> None:
    """``AgentService.execute`` 接受**已解析**的身份 —— 避免重复回查数据库。"""
    import inspect

    参数 = inspect.signature(AgentService.execute).parameters

    assert "identity" in 参数
    assert 参数["identity"].default is None
