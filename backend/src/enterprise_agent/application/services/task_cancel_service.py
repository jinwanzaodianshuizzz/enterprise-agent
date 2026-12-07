"""任务取消的应用层编排（Phase 2.0c · 切片 C · EA-2C0-T06 · 规格 §12）。

**这个服务做什么** —— 把一次「用户点停止」翻译成**一次落库 + 一次通知**：

.. code-block:: text

    ① 校验会话可见 + Task 属于该会话   → 不可见 ⇒ 404
    ② 推进状态：
       QUEUED           → CANCEL_REQUESTED → CANCELLED（尚未执行：直接取消）
       RUNNING 等       → CANCEL_REQUESTED（由 Worker 收敛）
       已 CANCELLED 等  → 不动（**幂等**）
    ③ 提交后发 Redis 取消通知（**加速**）

**PostgreSQL 是事实来源**（CLAUDE.md §4 红线 5 · ADR-0042 D10）——
Redis 通知只是让 Worker **更快**发现；Worker 收到通知后**仍要查 PG 确认**。
只信 Redis 的话，通知一丢就永远取消不掉。

**幂等**（规格 §12.1）—— 已取消再取消返回**当前状态**，**不报错**。

**不撤销外部业务副作用**（基线 §14.3）—— 「取消操作不等于外部业务副作用
已经撤销」。本切片没有外部业务操作（Tool 系统属 Phase 4），
但**语义写在这里**，Phase 4 接 Tool 时不得推翻。
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.exceptions import ResourceNotFoundError
from enterprise_agent.application.iam.identity import (
    IdentityProvider,
    parse_identity_uuid,
)
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.channels import EventNotifier, cancel_channel
from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.repository import (
    TaskRepository,
    task_belongs_to,
)

logger = logging.getLogger(__name__)

__all__ = ["TaskCancelResult", "TaskCancelService"]


@dataclass(frozen=True)
class TaskCancelResult:
    """取消请求的结果。

    :param task_id: 被取消的 Task 标识。
    :param session_id: 所属会话标识。
    :param status: **取消后**的 Task 状态。
    """

    task_id: uuid.UUID
    session_id: uuid.UUID
    status: str


class TaskCancelService:
    """任务取消的应用层编排。

    :param session_factory: 数据库会话工厂 —— 服务层据此划定事务边界。
    :param identity_provider: 身份提供方 —— 服务端解析身份。
    :param sessions: 会话编排器（可见性校验）。
    :param tasks: Task 编排器（状态推进）。
    :param task_repository: Task 仓储（读当前状态）。
    :param notifier: 取消通知出口；``None`` 时**不发通知** ——
        Worker 仍会**周期性查 PG** 兜底，取消照样收敛。
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        identity_provider: IdentityProvider,
        sessions: SessionManager,
        tasks: TaskManager,
        task_repository: TaskRepository,
        notifier: EventNotifier | None = None,
    ) -> None:
        """构造服务（**不建立连接**）。"""
        self._session_factory = session_factory
        self._identity_provider = identity_provider
        self._sessions = sessions
        self._tasks = tasks
        self._task_repository = task_repository
        self._notifier = notifier

    async def cancel_task(
        self,
        *,
        bearer_token: str | None,
        session_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> TaskCancelResult:
        """请求取消一个 Task（**幂等**）。

        :param bearer_token: 请求携带的 Bearer 令牌。
        :param session_id: 目标会话标识。
        :param task_id: 目标 Task 标识。
        :return: 取消后的状态。
        :raises ResourceNotFoundError: 会话或 Task 不可见（**404**）。
        """
        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = parse_identity_uuid(identity.user_id, field="user_id")

        async with transaction(self._session_factory) as session:
            record = await self._sessions.find_visible(
                session,
                session_id=session_id,
                tenant_id=tenant_id,
                user_id=user_id,
            )
            if record is None:
                raise ResourceNotFoundError(
                    "会话不存在", details={"session_id": str(session_id)}
                )
            task = await self._task_repository.find_by_id(session, task_id)
            if task is None or not task_belongs_to(
                task, session_id=session_id, tenant_id=tenant_id
            ):
                raise ResourceNotFoundError(
                    "任务不存在", details={"task_id": str(task_id)}
                )

            # **状态推进归 Runtime** —— 接入层只表达「请求取消」，
            # 不自己拼状态机（票面 T06 2.3 的落点：``runtime/task/manager.py``）。
            try:
                updated = await self._tasks.request_cancel(
                    session,
                    tenant_id=tenant_id,
                    task_id=task_id,
                    completed_at=datetime.now(UTC),
                )
                status = updated.status
            except InvalidStateTransitionError:
                # **并发** —— 状态被他人改变；重新读一次，按**当前状态**
                # 返回（取消请求本身是幂等的）。
                current = await self._task_repository.find_by_id(session, task_id)
                status = "" if current is None else current.status

        # —— **提交之后**才发通知 ——
        # 顺序不可颠倒：Worker 收到通知去查 PG 时，状态必须已经可查。
        await self._notify(task_id=task_id)

        return TaskCancelResult(task_id=task_id, session_id=session_id, status=status)

    async def _notify(self, *, task_id: uuid.UUID) -> None:
        """发取消通知 —— **失败静默吞掉**。

        **为什么不让通知失败冒泡** —— PG 状态**已经**是 ``CANCEL_REQUESTED``，
        Worker 的**周期性查 PG** 会兜底；通知只是加速器。

        :param task_id: 被取消的 Task 标识。
        """
        if self._notifier is None:
            return
        body = json.dumps({"task_id": str(task_id)}, ensure_ascii=False)
        try:
            await self._notifier.publish(cancel_channel(str(task_id)), body)
        except Exception:
            logger.debug("取消通知发送失败（已忽略，Worker 会兜底轮询）", exc_info=True)


