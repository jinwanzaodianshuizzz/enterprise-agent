"""Task 创建的应用层编排（Phase 2.0e · EA-2E0-T04 · 规格 §7）。

**这个服务做什么** —— 把一次「用户提交」翻译成**一次落库**：

.. code-block:: text

    ① 校验会话对当前身份可见     → 不可见 ⇒ 404
    ② 解析本租户已发布的配置快照 → 没有   ⇒ 503
    ③ 同事务：建 Task（连带登记 Outbox 事件）
    ④ 同事务：落一条 user 消息（带 task_id，run_id 为 NULL）
    ⑤ 返回 202 + {request_id, task_id, session_id, status}

**为什么编排单独一个 Service**（规格 §6.3）—— 本端点要开**一个事务**
并在其中跨三个 Manager（会话 / 配置 / 消息 / Task）；
事务边界写在路由里会让「路由层不许写业务逻辑」这条纪律失守，
而「幂等命中 ⇒ 不重复落消息」这段编排逻辑也**必须**有地方放单元测试。

**事务边界在服务层**（CLAUDE.md §6.1）—— Runtime 的 Manager 一律
**不开事务**（外部传入会话），事务由本服务用基础设施层的 ``transaction()``
划定。**user 消息与 Task 必须同生共死** —— 否则会留下
「消息写了但 Task 没建成」的孤儿消息：Task 没建成就永远没有 Worker
来回答，消息历史里出现一条**没有回答的提问**，且无任何机制能发现它。

**落库顺序是「先 Task、后 user 消息」** —— ``agent_message.task_id``
是**指向** ``runtime.agent_task.id`` 的外键，Task 行不存在时
**插不进**带 ``task_id`` 的消息。规格 §7.7 的示意顺序是逻辑顺序
（同一个事务里的三件事），不是物理顺序。

**幂等命中不落第二条 user 消息**（规格 D8 / 分叉点 J3）——
幂等命中的语义是「同一次提交被重复送达」；
落第二条消息会让消息历史里出现**重复的提问**。
**判据是「这个 Task 是否已经有 user 消息」** —— 那正是要维持的不变式，
比「先查后写」更贴近事实：即便并发窗口里另一个请求刚建好同一个 Task，
它也已经落下了那条 user 消息，本次就不会重复落。

**幂等的语义全部在 Runtime 侧**（ADR-0035）—— 本服务**只负责把键传下去**，
不做「先查后写」（规格 §8.4）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    ResourceNotFoundError,
)
from enterprise_agent.application.config.repository import ConfigSnapshotRepository
from enterprise_agent.application.iam.identity import (
    IdentityProvider,
    parse_identity_uuid,
)
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.message.models import MessageRole
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager

__all__ = ["TaskCreated", "TaskService"]


@dataclass(frozen=True)
class TaskCreated:
    """Task 创建的结果。"""

    #: 本次创建（或幂等命中）的 Task 标识。
    task_id: uuid.UUID
    #: 目标会话标识。
    session_id: uuid.UUID
    #: Task 当前状态 —— 新建时为 ``QUEUED``。
    status: str


class TaskService:
    """Task 创建的应用层编排。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        identity_provider: IdentityProvider,
        tasks: TaskManager,
        messages: MessageManager,
        sessions: SessionManager,
        configs: ConfigSnapshotRepository,
    ) -> None:
        """构造服务。

        :param session_factory: 数据库会话工厂 —— 服务层据此划定事务边界。
        :param identity_provider: 可信身份提供方。
        :param tasks: Task 编排器。
        :param messages: 消息编排器。
        :param sessions: 会话编排器。
        :param configs: 配置快照**只读**仓储。
        """
        self._session_factory = session_factory
        self._identity_provider = identity_provider
        self._tasks = tasks
        self._messages = messages
        self._sessions = sessions
        self._configs = configs

    async def create_task(
        self,
        *,
        bearer_token: str | None,
        session_id: uuid.UUID,
        query: str,
        metadata: dict[str, Any] | None = None,
        idempotency_key: uuid.UUID | None = None,
    ) -> TaskCreated:
        """创建一个 Task（并落一条 user 消息）。

        :param bearer_token: 请求携带的 Bearer 令牌 —— 透传给身份提供方。
        :param session_id: 目标会话标识。
        :param query: 用户输入。
        :param metadata: 附加元数据 —— 只进 ``input_payload``。
        :param idempotency_key: 业务幂等键 —— ``None`` 表示不参与去重。
        :return: Task 标识与状态。
        :raises ResourceNotFoundError: 会话不存在或不属于当前身份（**404**）。
        :raises DependencyUnavailableError: 本租户无已发布的配置快照（**503**）。
        :raises TaskIdempotencyConflictError: 幂等键命中另一个会话的 Task
            （**400**）。
        """
        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = parse_identity_uuid(identity.user_id, field="user_id")

        async with transaction(self._session_factory) as session:
            # —— ① 校验会话可见（不存在 / 不可见 ⇒ 404）——
            record = await self._sessions.find_visible(
                session,
                session_id=session_id,
                tenant_id=tenant_id,
                user_id=user_id,
            )
            if record is None:
                # **不区分「不存在」与「无权看」** —— 403 等于确认了它存在。
                raise ResourceNotFoundError(
                    "会话不存在",
                    details={"session_id": str(session_id)},
                )

            # —— ② 解析本租户已发布的配置快照（没有 ⇒ 503）——
            snapshot = await self._configs.find_published_for_tenant(session, tenant_id)
            if snapshot is None:
                raise DependencyUnavailableError(
                    "本租户尚未发布配置快照，任务创建能力当前不可用",
                    details={"reason": "config_snapshot_not_published"},
                )

            # —— ③ 建 Task（**同事务**登记 Outbox 事件）——
            task = await self._tasks.create_task(
                session,
                tenant_id=tenant_id,
                session_id=session_id,
                user_id=user_id,
                input_payload=_build_input_payload(query, metadata),
                config_snapshot_id=snapshot.id,
                idempotency_key=(str(idempotency_key) if idempotency_key is not None else None),
            )

            # —— ④ 落 user 消息（**幂等命中时不重复落**）——
            if not await self._has_user_message(session, session_id, task.id):
                await self._messages.append_message(
                    session,
                    tenant_id=tenant_id,
                    session_id=session_id,
                    role=MessageRole.USER.value,
                    content=query,
                    task_id=task.id,
                    # **Run 尚未创建** —— user 消息的 ``run_id`` 为 ``NULL``。
                    run_id=None,
                )

        return TaskCreated(
            task_id=task.id,
            session_id=session_id,
            status=task.status,
        )

    async def _has_user_message(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> bool:
        """该 Task 是否**已经**有了一条 user 消息。

        **不变式** —— 「一个 Task 对应一条 user 消息」。
        幂等命中时既有 Task 已经带着那条消息，本次**不再重复落**。

        :param session: 当前事务的会话。
        :param session_id: 所属会话标识。
        :param task_id: Task 标识。
        :return: 已存在返回 ``True``。
        """
        records = await self._messages.list_messages(session, session_id)
        return any(
            record.task_id == task_id and record.role == MessageRole.USER.value
            for record in records
        )


def _build_input_payload(
    query: str,
    metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    """构造 Task 的输入载荷。

    **与** ``POST /agent/execute`` **同构**（规格 D14）——
    ``{"query": ..., "metadata": {...}?}``；Worker 侧只取 ``query``。

    :param query: 用户输入。
    :param metadata: 附加元数据 —— 可空。
    :return: 输入载荷字典。
    """
    payload: dict[str, Any] = {"query": query}
    if metadata is not None:
        payload["metadata"] = metadata
    return payload
