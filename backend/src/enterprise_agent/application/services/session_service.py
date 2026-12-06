"""会话服务 —— 应用层编排（Phase 1.2 · EA-1120-T05）。

**这个服务做什么** —— 把「会话与消息的持久化」与「Agent 执行」串成
**一次请求-响应**（基线 §十九 Phase 1 验收第 5 条）：

```
校验归属 → 落 user 消息 → 执行 Agent → 落 assistant 消息 → 返回
```

**为什么落 Application 层** —— 这是**跨层编排**：Runtime 层管数据
（Session / Message），Harness 层管推理（AgentEngine）。Runtime 层
**不得**反向依赖 Harness（``CLAUDE.md`` §3 红线 1），Harness 层也不该
知道「消息要落库」。Application 层是唯一合法的汇合点
（边界文档 §8.1 允许「Application → Harness / Runtime」）。

**事务边界** —— 划在**服务层**，不在路由层：

* 写路径用 ``transaction()``（Infrastructure 层提供），读路径用
  ``read_session()``；
* **模型调用不在任何事务内** —— 一次调用可能耗时数十秒，
  持有数据库事务跨越它会长时间占用连接并阻塞 vacuum；
* 因此 user 消息与 assistant 消息是**两次独立事务**
  （ADR-0039 D5）。

**身份只解析一次** —— 令牌身份每次解析都要回查数据库（校验用户状态
与角色）。本服务解析一次，既用于**归属过滤**，也用于**执行上下文**。

**身份标识必须是 UUID** —— ``iam.tenant.id`` / ``iam.user.id`` 是
``uuid`` 列，而 ``AuthenticatedIdentity`` 携带的是**字符串**。
令牌身份给出的是真实 UUID 串；开发态身份给出的是运维配置的字符串，
若它不是合法 UUID，则**无法定位到任何租户 / 用户行**
（本服务会因此拒绝，而不会静默写入错误的租户）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    ResourceNotFoundError,
)
from enterprise_agent.application.iam.identity import (
    IdentityProvider,
)
from enterprise_agent.application.services.agent_service import AgentService
from enterprise_agent.harness.engine.errors import AgentValidationError
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.message.models import MessageRole
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.shared.utils.ids import new_uuid7

__all__ = [
    "MessageItem",
    "SendMessageResult",
    "SessionCreated",
    "SessionItem",
    "SessionService",
]


@dataclass(frozen=True)
class SessionCreated:
    """新建会话的结果。"""

    session_id: uuid.UUID
    thread_id: uuid.UUID
    created_at: datetime


@dataclass(frozen=True)
class SessionItem:
    """会话列表项。"""

    session_id: uuid.UUID
    thread_id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MessageItem:
    """消息列表项。"""

    message_id: uuid.UUID
    role: str
    content: str
    seq: int
    created_at: datetime


@dataclass(frozen=True)
class SendMessageResult:
    """发消息的结果。"""

    request_id: str
    session_id: uuid.UUID
    message_id: uuid.UUID
    answer: str
    model: str
    usage: dict[str, int] | None


class SessionService:
    """会话与消息的应用层编排。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        identity_provider: IdentityProvider,
        agent_service: AgentService,
        sessions: SessionManager | None = None,
        messages: MessageManager | None = None,
    ) -> None:
        """构造服务。

        :param session_factory: 数据库会话工厂 —— 服务层据此划定事务边界。
        :param identity_provider: 可信身份提供方。
        :param agent_service: Agent 执行服务 —— 提供「执行一次交互」的能力。
        :param sessions: 会话编排器；``None`` 时自建一个。
        :param messages: 消息编排器；``None`` 时自建一个。
        """
        self._session_factory = session_factory
        self._identity_provider = identity_provider
        self._agent_service = agent_service
        self._sessions = sessions if sessions is not None else SessionManager()
        self._messages = messages if messages is not None else MessageManager()

    # ------------------------------------------------------------------
    # 建会话
    # ------------------------------------------------------------------

    async def create_session(
        self,
        *,
        bearer_token: str | None,
    ) -> SessionCreated:
        """建立会话并落库。

        **``id`` 与 ``thread_id`` 是两个不同的 UUID**（ADR-0039 D1）：
        前者是会话行的主键，后者是 LangGraph Checkpointer 的会话标识。
        两者由**两次独立的生成调用**产生（``id`` 由 ORM 的
        ``default=new_uuid7`` 在 INSERT 时生成，``thread_id`` 在此显式生成），
        取值必然不同。

        :param bearer_token: 请求携带的 Bearer 令牌 —— 透传给身份提供方。
        :return: 新建会话的结果。
        :raises DependencyUnavailableError: 身份标识不是合法 UUID。
        """
        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = _parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = _parse_identity_uuid(identity.user_id, field="user_id")

        async with transaction(self._session_factory) as session:
            created = await self._sessions.create_session(
                session,
                tenant_id=tenant_id,
                # **独立生成** —— 与 ORM 生成的 ``id`` 不是同一个值。
                thread_id=new_uuid7(),
                title=None,
                created_by=user_id,
            )

        return SessionCreated(
            session_id=created.id,
            thread_id=created.thread_id,
            created_at=created.created_at,
        )

    # ------------------------------------------------------------------
    # 列会话
    # ------------------------------------------------------------------

    async def list_sessions(
        self,
        *,
        bearer_token: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[SessionItem], int]:
        """列出当前身份可见的会话。

        :param bearer_token: 请求携带的 Bearer 令牌 —— 透传给身份提供方。
        :param limit: 返回条数上限。
        :param offset: 跳过条数。
        :return: ``(会话列表, 可见会话总数)``。
        :raises DependencyUnavailableError: 身份标识不是合法 UUID。
        """
        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = _parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = _parse_identity_uuid(identity.user_id, field="user_id")

        async with read_session(self._session_factory) as session:
            records = await self._sessions.list_visible(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                limit=limit,
                offset=offset,
            )
            total = await self._sessions.count_visible(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
            )

        return [
            SessionItem(
                session_id=record.id,
                thread_id=record.thread_id,
                title=record.title,
                created_at=record.created_at,
                updated_at=record.updated_at,
            )
            for record in records
        ], total

    # ------------------------------------------------------------------
    # 取消息历史
    # ------------------------------------------------------------------

    async def list_messages(
        self,
        *,
        bearer_token: str | None,
        session_id: uuid.UUID,
    ) -> list[MessageItem]:
        """取会话的消息历史（按 ``seq`` 升序）。

        :param bearer_token: 请求携带的 Bearer 令牌 —— 透传给身份提供方。
        :param session_id: 会话标识。
        :return: 消息列表。
        :raises ResourceNotFoundError: 会话不存在或不属于当前身份。
        :raises DependencyUnavailableError: 身份标识不是合法 UUID。
        """
        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = _parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = _parse_identity_uuid(identity.user_id, field="user_id")

        async with read_session(self._session_factory) as session:
            await self._require_visible_session(session, session_id, tenant_id, user_id)
            records = await self._messages.list_messages(session, session_id)

        return [
            MessageItem(
                message_id=record.id,
                role=record.role,
                content=record.content,
                seq=record.seq,
                created_at=record.created_at,
            )
            for record in records
        ]

    # ------------------------------------------------------------------
    # 发消息（落库 + 执行）
    # ------------------------------------------------------------------

    async def send_message(
        self,
        *,
        bearer_token: str | None,
        session_id: uuid.UUID,
        content: str,
        request_id: str,
    ) -> SendMessageResult:
        """发一条消息：落 user 消息 → 执行 Agent → 落 assistant 消息。

        **user 消息先落库**（ADR-0039 D5）：执行可能失败，若先执行后落库，
        失败时这次提问**完全不留痕** —— 先落 user 消息让失败也留下记录，
        符合「PostgreSQL 是事实来源」（``CLAUDE.md`` §4 红线 5）。

        **模型调用不在事务内** —— user 消息与 assistant 消息是
        **两次独立事务**。

        :param bearer_token: 请求携带的 Bearer 令牌 —— 透传给身份提供方。
        :param session_id: 会话标识。
        :param content: 用户输入。
        :param request_id: 请求追踪 ID —— 与日志、错误信封同源。
        :return: 执行结果与 assistant 消息的标识。
        :raises AgentValidationError: ``content`` 为空白串（**400**）。
        :raises ResourceNotFoundError: 会话不存在或不属于当前身份。
        :raises DependencyUnavailableError: 身份标识不是合法 UUID。
        """
        # **空白判定放在落库之前** —— 否则会先写一条空消息再失败。
        if not isinstance(content, str) or not content.strip():
            raise AgentValidationError("content 不能为空")

        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = _parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = _parse_identity_uuid(identity.user_id, field="user_id")

        # —— 步骤 1：校验会话归属（不存在 / 不可见 ⇒ 404）——
        async with read_session(self._session_factory) as session:
            await self._require_visible_session(session, session_id, tenant_id, user_id)

        # —— 步骤 2：落 user 消息（独立事务）——
        async with transaction(self._session_factory) as session:
            await self._messages.append_message(
                session,
                tenant_id=tenant_id,
                session_id=session_id,
                role=MessageRole.USER.value,
                content=content,
            )
            await self._sessions.touch(session, session_id)

        # —— 步骤 3：执行 Agent（**不在任何事务内**）——
        response = await self._agent_service.execute(
            query=content,
            request_id=request_id,
            identity=identity,
        )

        # —— 步骤 4：落 assistant 消息（独立事务）——
        async with transaction(self._session_factory) as session:
            assistant = await self._messages.append_message(
                session,
                tenant_id=tenant_id,
                session_id=session_id,
                role=MessageRole.ASSISTANT.value,
                content=response["answer"],
                message_metadata=_build_metadata(response),
            )
            await self._sessions.touch(session, session_id)

        return SendMessageResult(
            request_id=request_id,
            session_id=session_id,
            message_id=assistant.id,
            answer=response["answer"],
            model=response.get("model", ""),
            usage=response.get("usage"),
        )

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    async def _require_visible_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> None:
        """要求会话**存在且**当前身份可见 —— 否则抛 404。

        **不区分「不存在」与「无权看」** —— 两种情形都返回同一 404，
        不泄露「这个会话存在但不属于你」。
        """
        record = await self._sessions.find_visible(
            session,
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
        )
        if record is None:
            raise ResourceNotFoundError(
                "会话不存在",
                details={"session_id": str(session_id)},
            )


def _parse_identity_uuid(value: str, *, field: str) -> uuid.UUID:
    """把身份携带的**字符串**标识转成 UUID。

    :param value: 身份提供方给出的标识（字符串）。
    :param field: 字段名 —— 用于诊断。
    :return: 对应的 UUID。
    :raises DependencyUnavailableError: 标识不是合法 UUID。
    """
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise DependencyUnavailableError(
            "身份标识无法解析，当前能力不可用",
            details={"reason": "IDENTITY_ID_NOT_UUID", "field": field},
        ) from exc


def _build_metadata(response: dict[str, Any]) -> dict[str, Any] | None:
    """把执行响应里的模型与用量整理成消息元数据。

    **只存可公开的信息** —— 模型名与 token 用量；**不放**请求上下文
    与内部诊断（``CLAUDE.md`` §4 红线 14）。
    """
    metadata: dict[str, Any] = {}
    model = response.get("model")
    if model:
        metadata["model"] = model
    usage = response.get("usage")
    if usage:
        metadata["usage"] = usage
    return metadata or None
