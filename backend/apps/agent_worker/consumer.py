"""Agent Worker 的**消息处理**与**消费循环**（组合层）。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §9 / §10；
Phase 2.0c · 切片 C · EA-2C0-T04 / T06 · 规格 §10 / §12）

**这个模块是什么** —— 把一条队列消息变成「一次真实的执行」：

.. code-block:: text

    收到消息
      ├─ 反序列化 → TaskDispatchMessage（不合契约 → 抛错 → NACK 进死信）
      ├─ 取 Task 行（**租户由行反查**，不信消息里的 tenant_id）
      ├─ ensure_run(task_id, attempt)      ← 幂等：重复消息只建一条 Run
      ├─ 状态闸门：Run 已在跑 / 已终态 → **不重复执行**，直接 ACK
      ├─ 申请 Lease → 拿 fencing_token      ← 执行权
      ├─ 推进 Run / Task → RUNNING（条件 UPDATE；别人抢先 → 不执行）
      ├─ **校验租约仍然有效** → 失权即放弃执行
      ├─ publish(TASK_STARTED)
      ├─ 调 Harness 执行（**不在事务里**）
      ├─ 回写 Run / Task 终态（**先校验租约仍然有效**）
      ├─ publish(MESSAGE_COMPLETED / TASK_COMPLETED / TASK_FAILED)
      ├─ 登记 Checkpoint 引用（**对照过实际状态**）
      └─ 释放 Lease

**执行成功后落 assistant 消息**（Phase 2.0e · EA-2E0-T05）——
回写时**先落 assistant 消息（带 ``task_id`` 与 ``run_id``）、再转终态**，
两者在**同一个事务**里。这是 ADR-0019 R3「助手消息必须有 ``task_id``」
的**唯一落点** —— 同步路径（``POST /sessions/{id}/messages``）的
assistant 消息**继续恒为** ``NULL``（ADR-0041 D4 收窄了适用范围）。

**三条纪律**（规格 §9.2 / §9.3 / §10.3）：

1. **执行不在事务里** —— 一次 Agent 执行是长耗时的外部调用，
   绝不能持有数据库事务跨越它（连接池会被打满，长事务还会拖住锁）；
2. **租户由数据反查** —— 消息里的标识符**不可信**（RabbitMQ 不是权限来源，
   CLAUDE.md §4 红线 9 的同构纪律）；
3. **状态写入前校验执行权** —— 过期 Worker 不得继续写 Runtime 状态
   （CLAUDE.md §5.9）。校验点落在**编排层**（规格 §10.3 · ADR-0033 D4），
   Ports 签名不变宽。

**「不重复执行」的闸门**（规格 §9.4）—— 闸门就是 **Run 状态机**本身：
只有 ``PENDING`` 的 Run 才执行；「推进到 ``RUNNING``」用**条件 UPDATE**，
受影响行数为 0 说明**别人抢先了** → 不执行、直接 ACK。

**生命周期事件**（Phase 2.0c · 切片 C · 规格 §10.1）——
Worker 是**生命周期事件**的产生者：``TASK_STARTED`` /
``MESSAGE_COMPLETED`` / ``TASK_COMPLETED`` / ``TASK_FAILED`` /
``TASK_CANCELLED`` / ``ERROR``。事件经 ``EventPort``（Runtime 的窄接口）
发布 —— Worker **不直接写** ``runtime.agent_event``。

**取消感知是双路的**（规格 §12.3 · ADR-0042 D10）——
**PostgreSQL 的 Task 状态是事实来源**，Redis 通知只是**加速**：
收到通知**立即查 PG 确认**，另有**周期性查 PG** 兜底（通知可能丢）。
只信 Redis 的话，通知一丢就永远取消不掉。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from enterprise_agent.application.iam.repository import UserRoleRepository
from enterprise_agent.infrastructure.redaction import redact_connection_urls_in_text
from enterprise_agent.runtime.channels import EventSubscription, cancel_channel
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.errors import InvalidStateTransitionError, TaskNotFoundError
from enterprise_agent.runtime.event.models import AgentEventType
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.message.models import MessageRole
from enterprise_agent.runtime.messaging.contracts import (
    TaskDispatchMessage,
    parse_task_dispatch,
)
from enterprise_agent.runtime.ports.event_port import EventPort
from enterprise_agent.runtime.ports.messaging_port import MessagePort, ReceivedMessage
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.repository import RunRecord
from enterprise_agent.runtime.scopes import SessionScope
from enterprise_agent.runtime.session.repository import SessionRepository
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository
from enterprise_agent.runtime.worker.lease_manager import LeaseGrant, LeaseManager
from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.execution_context import ExecutionContext

from .executor import TaskExecutor
from .options import WorkerOptions

logger = logging.getLogger(__name__)

__all__ = ["TaskDispatchHandler", "WorkerConsumer"]

#: Task 的输入载荷里**用户输入**的字段名。
#:
#: **这是 Task 创建方与 Worker 之间的字段约定** —— ``input_payload`` 是
#: JSONB，Worker 只认这一个键；键不存在或不是非空字符串 ⇒ 该 Task
#: **无法执行**（明确失败，不静默用空查询去跑）。
QUERY_FIELD = "query"

#: 取消感知时**周期性查 PG** 的间隔（秒）。
#:
#: **兜底通道** —— Redis 通知可能丢；这条轮询保证取消最终一定收敛。
#: 取 1 秒：取消是「用户点停止」，用户等待的耐心以秒计。
CANCEL_POLL_INTERVAL_SECONDS = 1.0


class CheckpointReader(Protocol):
    """读取 Checkpointer 最新 checkpoint 的**窄接口**。

    **为什么是 Protocol** —— Checkpointer 的**实现包**的唯一合法归属是
    ``infrastructure/database/``（架构守卫规则五）；组合层不 import 它的
    实现，只声明**用到的那个方法**。
    """

    async def aget_tuple(self, config: Any) -> Any:
        """读回某个线程的最新 checkpoint。

        :param config: LangGraph 的 ``RunnableConfig`` —— 至少带
            ``configurable.thread_id``。
        :return: checkpoint 元组；该线程还没有 checkpoint 时返回 ``None``。
        """
        ...


class TaskDispatchHandler:
    """「Task 被创建了」这条消息的处理入口。

    **依赖注入**：仓储、Manager、执行入口、事务作用域全部外部注入 ——
    生产代码不感知「连接从哪来」「模型怎么跑」。

    :param tasks: Task 仓储 —— 按消息里的 ``task_id`` 反查租户与输入。
    :param task_manager: Task 编排器。
    :param run_manager: Run 编排器。
    :param lease_manager: 租约编排器。
    :param executor: 执行入口。
    :param write_scope: **写会话作用域**（短事务）。
    :param read_scope: **读会话作用域**。
    :param options: Worker 运行参数。
    :param roles: 角色查询仓储；``None`` 时不查角色（上下文里角色为空）。
    :param messages: 消息编排器 —— 执行成功后回写 assistant 消息；
        ``None`` 时自建一个。
    :param events: 事件发布出口；``None`` 时**不发任何事件**
        （事件是观测数据，缺它不影响执行）。
    :param sessions: 会话仓储 —— 反查 ``thread_id``（Checkpoint 用）。
    :param checkpointer: Checkpointer 读取口；``None`` 时不登记引用。
    :param checkpoints: Checkpoint 引用协调器；``None`` 时不登记引用。
    :param cancel_bus: 取消通知订阅口；``None`` 时**只靠周期性查 PG 兜底**。
    """

    def __init__(
        self,
        *,
        tasks: TaskRepository,
        task_manager: TaskManager,
        run_manager: RunManager,
        lease_manager: LeaseManager,
        executor: TaskExecutor,
        write_scope: SessionScope,
        read_scope: SessionScope,
        options: WorkerOptions,
        roles: UserRoleRepository | None = None,
        messages: MessageManager | None = None,
        events: EventPort | None = None,
        sessions: SessionRepository | None = None,
        checkpointer: CheckpointReader | None = None,
        checkpoints: CheckpointCoordinator | None = None,
        cancel_bus: EventSubscription | None = None,
    ) -> None:
        """构造处理器（**不建立连接**）。"""
        self._tasks = tasks
        self._task_manager = task_manager
        self._run_manager = run_manager
        self._lease_manager = lease_manager
        self._executor = executor
        self._write_scope = write_scope
        self._read_scope = read_scope
        self._options = options
        self._roles = roles
        self._messages = messages if messages is not None else MessageManager()
        self._events = events
        self._sessions = sessions if sessions is not None else SessionRepository()
        self._checkpointer = checkpointer
        self._checkpoints = checkpoints
        self._cancel_bus = cancel_bus

    # -- 主流程 ----------------------------------------------------------------

    async def __call__(self, message: ReceivedMessage) -> None:
        """处理一条消息。

        **正常返回 = 消息被确认（ACK）**；抛异常 = 消息被拒绝（NACK，
        不重新入队，去处是死信队列）—— 确认语义由端口适配器独占。

        :param message: 已收到的消息。
        :raises TaskNotFoundError: 消息指向的 Task 不存在（毒消息）。
        :raises pydantic.ValidationError: 载荷不符合消息契约（毒消息）。
        """
        contract = parse_task_dispatch(message.body)

        task = await self._load_task(contract.task_id)
        if task is None:
            # **毒消息** —— Task 不存在，再投一次也找不到。明确失败，
            # 让它进死信队列，而不是无声消失。
            raise TaskNotFoundError(task_id=contract.task_id)

        async with self._write_scope() as session:
            run = await self._run_manager.ensure_run(
                session,
                tenant_id=task.tenant_id,
                task_id=task.id,
                attempt=contract.attempt,
            )

        if run.status != RunStatus.PENDING:
            # **闸门**（规格 §9.4）—— Run 已在跑（另一次投递） 或 已终态：
            # **不重复执行**，直接 ACK。
            logger.info(
                "跳过执行：Run 不在 PENDING（run_id=%s status=%s task_id=%s）",
                run.id,
                run.status,
                task.id,
            )
            return

        async with self._write_scope() as session:
            lease = await self._lease_manager.acquire(
                session,
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                ttl_seconds=self._options.lease_ttl_seconds,
            )

        try:
            if not await self._claim_running(task, run, lease):
                return
            if not await self._lease_is_valid(lease):
                logger.warning("执行前租约已失效，放弃执行：run_id=%s", run.id)
                return
            # —— **执行开始**（规格 §10.1）——
            await self._publish_event(
                task,
                run,
                AgentEventType.TASK_STARTED,
                {"attempt": contract.attempt},
            )
            await self._execute_and_write_back(contract, task, run, lease)
        finally:
            await self._release_lease(lease)

    # -- 各步骤 ----------------------------------------------------------------

    async def _load_task(self, task_id: uuid.UUID) -> TaskRecord | None:
        """按 ``task_id`` 读 Task 行 —— **租户由行反查**。

        :param task_id: 消息里的 Task 标识。
        :return: Task 领域值对象；不存在返回 ``None``。
        """
        async with self._read_scope() as session:
            return await self._tasks.find_by_id(session, task_id)

    async def _claim_running(
        self,
        task: TaskRecord,
        run: RunRecord,
        lease: LeaseGrant,
    ) -> bool:
        """把 Run 与 Task 推进到「运行中」—— **条件 UPDATE** 决定胜负。

        **两个状态推进在同一个事务里** —— 要么都成，要么都不成：
        只推进一半会留下「Run 在跑、Task 还排队」或反之的**不一致状态**。

        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param lease: 租约凭证（写入 Run 的认领 Worker）。
        :return: 抢到执行权返回 ``True``；**别人抢先**返回 ``False``。
        """
        try:
            async with self._write_scope() as session:
                await self._run_manager.transition_run(
                    session,
                    tenant_id=task.tenant_id,
                    run_id=run.id,
                    to_status=RunStatus.RUNNING,
                    worker_id=lease.worker_id,
                    started_at=datetime.now(UTC),
                )
                await self._task_manager.transition_task(
                    session,
                    tenant_id=task.tenant_id,
                    task_id=task.id,
                    to_status=TaskStatus.RUNNING,
                )
        except InvalidStateTransitionError:
            # **别人抢先了** —— 条件更新受影响行数为 0（并发）。
            # 事务已随异常回滚（两个状态都没推进）。
            logger.info(
                "未抢到执行权：Run / Task 状态已被他人改变（run_id=%s task_id=%s）",
                run.id,
                task.id,
            )
            return False
        return True

    async def _execute_and_write_back(
        self,
        contract: TaskDispatchMessage,
        task: TaskRecord,
        run: RunRecord,
        lease: LeaseGrant,
    ) -> None:
        """执行一次 Agent，并把结果**如实**回写到状态。

        **执行期间有续租协程** —— 租约到期即失权；续租失败（被抢占 /
        已过期）⇒ **取消执行**并**放弃写状态**。

        **执行期间有取消感知**（规格 §12.3）—— Redis 通知 + 周期性查 PG。

        :param contract: 消息契约。
        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param lease: 本次执行的租约凭证。
        """
        context = await self._build_context(contract, task, run)
        query = self._extract_query(task)

        lost = asyncio.Event()
        cancelled = asyncio.Event()
        execution = asyncio.create_task(self._executor.execute(context, query))
        renewal = asyncio.create_task(self._renew_loop(lease, execution, lost))
        poll = asyncio.create_task(
            self._cancel_poll_loop(task, execution, cancelled)
        )
        listener: asyncio.Task[None] | None = None
        if self._cancel_bus is not None:
            listener = asyncio.create_task(
                self._cancel_listener(self._cancel_bus, task, execution, cancelled)
            )
        try:
            # **答复文本必须接住** —— 它是 assistant 消息的正文
            # （Phase 2.0e · EA-2E0-T05：R3 生效的落点）。
            answer = await execution
        except asyncio.CancelledError:
            if lost.is_set():
                # **失权导致的取消** —— 不写状态（过期 Worker 不得产生
                # 有效副作用，CLAUDE.md §5.9）。
                logger.warning("执行期间失去租约，放弃写状态：run_id=%s", run.id)
                return
            if cancelled.is_set():
                # **用户主动取消** —— 收敛到 CANCELLED，**不发**
                # ``MESSAGE_COMPLETED``、**不落** assistant 消息
                # （规格 §12.4：半截答案不得被当作完成）。
                logger.info("执行期间收到取消请求，收敛到 CANCELLED：run_id=%s", run.id)
                await self._write_back_cancelled(task, run, lease)
                return
            raise
        except Exception as exc:
            logger.exception("执行失败：run_id=%s task_id=%s", run.id, task.id)
            await self._write_back(task, run, lease, succeeded=False, error=exc)
            return
        finally:
            renewal.cancel()
            poll.cancel()
            await asyncio.gather(renewal, poll, return_exceptions=True)
            if listener is not None:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

        await self._write_back(task, run, lease, succeeded=True, answer=answer)

    async def _renew_loop(
        self,
        lease: LeaseGrant,
        execution: asyncio.Task[str],
        lost: asyncio.Event,
    ) -> None:
        """定期续租 —— 续租失败即**失权**，并**取消执行**。

        **续租间隔取租约时长的三分之一** —— 三分之一的余量让一次
        「续租请求本身耗时」不至于直接导致失权。

        :param lease: 租约凭证。
        :param execution: 正在执行的 Agent 任务（失权时被取消）。
        :param lost: 失权信号（供调用方区分「失权取消」与「停机取消」）。
        """
        interval = max(self._options.lease_ttl_seconds / 3, 0.1)
        while True:
            await asyncio.sleep(interval)
            async with self._write_scope() as session:
                renewed = await self._lease_manager.renew(
                    session,
                    lease.lease_id,
                    fencing_token=lease.fencing_token,
                    ttl_seconds=self._options.lease_ttl_seconds,
                )
            if not renewed:
                logger.warning(
                    "续租失败，已失权：lease_id=%s token=%s",
                    lease.lease_id,
                    lease.fencing_token,
                )
                lost.set()
                execution.cancel()
                return

    async def _cancel_poll_loop(
        self,
        task: TaskRecord,
        execution: asyncio.Task[str],
        cancelled: asyncio.Event,
    ) -> None:
        """**周期性查 PG** —— 取消兜底通道（规格 §12.3）。

        **为什么必须有它** —— Redis 通知**可能丢**；只信 Redis 的话，
        通知一丢就永远取消不掉（ADR-0042 D10）。

        :param task: Task 领域值对象。
        :param execution: 正在执行的 Agent 任务（取消时被取消）。
        :param cancelled: 取消信号（供调用方识别「用户取消」）。
        """
        while True:
            await asyncio.sleep(CANCEL_POLL_INTERVAL_SECONDS)
            try:
                if await self._cancel_requested(task):
                    self._trigger_cancel(execution, cancelled)
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("取消状态轮询失败（已忽略，下一轮继续）")

    async def _cancel_listener(
        self,
        bus: EventSubscription,
        task: TaskRecord,
        execution: asyncio.Task[str],
        cancelled: asyncio.Event,
    ) -> None:
        """订阅 Redis 取消通知 —— **收到后立即查 PG 确认**（规格 §12.3）。

        **通知只是信号** —— Redis 消息可能被伪造、可能与 PG 提交有时序差；
        因此收到通知后**必须查 PG**确认 Task 真的处于 ``CANCEL_REQUESTED``。

        :param bus: 取消通知订阅口。
        :param task: Task 领域值对象。
        :param execution: 正在执行的 Agent 任务（取消时被取消）。
        :param cancelled: 取消信号。
        """
        try:
            async for _message in bus.messages(cancel_channel(str(task.id))):
                if await self._cancel_requested(task):
                    self._trigger_cancel(execution, cancelled)
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("取消通知订阅异常退出（已忽略）")

    async def _cancel_requested(self, task: TaskRecord) -> bool:
        """查 PG —— 该 Task 是否已被请求取消。

        :param task: Task 领域值对象。
        :return: 处于 ``CANCEL_REQUESTED`` 返回 ``True``。
        """
        async with self._read_scope() as session:
            current = await self._tasks.find_by_id(session, task.id)
        return current is not None and current.status == TaskStatus.CANCEL_REQUESTED.value

    @staticmethod
    def _trigger_cancel(execution: asyncio.Task[str], cancelled: asyncio.Event) -> None:
        """标记取消并**中断执行**。

        :param execution: 正在执行的 Agent 任务。
        :param cancelled: 取消信号。
        """
        if cancelled.is_set():
            return
        cancelled.set()
        execution.cancel()

    async def _write_back(
        self,
        task: TaskRecord,
        run: RunRecord,
        lease: LeaseGrant,
        *,
        succeeded: bool,
        error: Exception | None = None,
        answer: str | None = None,
    ) -> None:
        """回写 **assistant 消息** 与 Run / Task 的终态 —— **先校验执行权**。

        **失权就不写** —— 过期 Worker 的写入必须被拒绝
        （CLAUDE.md §5.9；规格 §10.3）。消息与状态**一并不写**。

        **顺序是「先消息、后终态」**（规格 D19）—— Task 状态是
        「客户端读到的真相」，assistant 消息是它的**载荷**；
        先落消息再转状态，Task 变 ``SUCCEEDED`` 时它的答案**一定已经可读**。

        **同一事务** —— assistant 消息与两次状态转换共用**同一个**
        ``async with self._write_scope()`` 块（规格 §11.3）。

        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param lease: 租约凭证。
        :param succeeded: 执行是否成功。
        :param error: 失败时的异常。
        :param answer: 执行产出的答复文本 —— 成功时用它落 assistant 消息。
        """
        if not await self._lease_is_valid(lease):
            logger.warning("失权后不写状态：run_id=%s task_id=%s", run.id, task.id)
            return

        error_code = None if succeeded else _error_category(error)
        error_message = None if succeeded else _error_summary(error)
        now = datetime.now(UTC)

        message_id: uuid.UUID | None = None
        message_persisted = True

        async with self._write_scope() as session:
            if succeeded and answer is not None:
                # **落库结果是显式的布尔** —— 不能拿「有没有拿到标识符」
                # 反推「落库成功没有」（规格 §7.1：``MESSAGE_COMPLETED`` 的
                # 载荷恒带 ``message_id`` 与 ``content``）。
                message_persisted, message_id = await self._append_assistant_message(
                    session, task=task, run=run, answer=answer
                )
            await self._run_manager.transition_run(
                session,
                tenant_id=task.tenant_id,
                run_id=run.id,
                to_status=RunStatus.SUCCEEDED if succeeded else RunStatus.FAILED,
                error_code=error_code,
                error_message=error_message,
                finished_at=now,
            )
            await self._task_manager.transition_task(
                session,
                tenant_id=task.tenant_id,
                task_id=task.id,
                to_status=TaskStatus.SUCCEEDED if succeeded else TaskStatus.FAILED,
                error_code=error_code,
                error_message=error_message,
                completed_at=now,
            )

        # —— **事务已提交**，事件可以发了 ——
        await self._publish_lifecycle_events(
            task,
            run,
            succeeded=succeeded,
            error_code=error_code,
            error_message=error_message,
            answer=answer,
            message_id=message_id,
            message_persisted=message_persisted,
        )
        await self._register_checkpoint_reference(task, run, lease)

    async def _publish_lifecycle_events(
        self,
        task: TaskRecord,
        run: RunRecord,
        *,
        succeeded: bool,
        error_code: str | None,
        error_message: str | None,
        answer: str | None,
        message_id: uuid.UUID | None,
        message_persisted: bool,
    ) -> None:
        """发布**终态相关**的生命周期事件（规格 §10.1）。

        **``MESSAGE_COMPLETED`` 在 assistant 消息落库成功之后发**（裁决 D2）——
        否则前端收到即回源重拉会拉到空消息。落库失败时**不发**该事件，
        改发 ``ERROR``。

        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param succeeded: 执行是否成功。
        :param error_code: 失败时的错误分类。
        :param error_message: 失败时的诊断摘要（**脱敏**后的事件载荷）。
        :param answer: 答复文本。
        :param message_id: assistant 消息标识；落库失败时为 ``None``。
        :param message_persisted: assistant 消息是否落库成功。
        """
        if succeeded:
            if message_persisted:
                # **载荷恒带 ``message_id`` 与 ``content``**（规格 §7.1）。
                payload: dict[str, Any] = {
                    "message_id": str(message_id) if message_id is not None else "",
                    "content": answer or "",
                }
                await self._publish_event(
                    task, run, AgentEventType.MESSAGE_COMPLETED, payload
                )
            else:
                # **消息没落进去** —— 终态照转（规格 D20），但**不发**
                # ``MESSAGE_COMPLETED``（半截答案不得被当作完成）。
                await self._publish_event(
                    task,
                    run,
                    AgentEventType.ERROR,
                    {
                        "code": ErrorCategory.INTERNAL_ERROR.value,
                        "category": ErrorCategory.INTERNAL_ERROR.value,
                        "message": "助手消息落库失败",
                    },
                )
            await self._publish_event(task, run, AgentEventType.TASK_COMPLETED, {})
            return

        await self._publish_event(
            task,
            run,
            AgentEventType.TASK_FAILED,
            {
                "error_code": error_code or ErrorCategory.INTERNAL_ERROR.value,
                "error_category": error_code or ErrorCategory.INTERNAL_ERROR.value,
                "message": error_message or "",
            },
        )

    async def _write_back_cancelled(
        self,
        task: TaskRecord,
        run: RunRecord,
        lease: LeaseGrant,
    ) -> None:
        """把被取消的执行收敛到 ``CANCELLED``（规格 §12.4）。

        **不发 ``MESSAGE_COMPLETED``、不落 assistant 消息** ——
        半截答案不得被当作完成（US-07）。

        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param lease: 本次执行的租约凭证。
        """
        if not await self._lease_is_valid(lease):
            logger.warning("失权后不写状态：run_id=%s task_id=%s", run.id, task.id)
            return

        now = datetime.now(UTC)
        async with self._write_scope() as session:
            await self._run_manager.transition_run(
                session,
                tenant_id=task.tenant_id,
                run_id=run.id,
                to_status=RunStatus.CANCELLED,
                finished_at=now,
            )
            await self._task_manager.transition_task(
                session,
                tenant_id=task.tenant_id,
                task_id=task.id,
                to_status=TaskStatus.CANCELLED,
                completed_at=now,
            )

        await self._publish_event(task, run, AgentEventType.TASK_CANCELLED, {})

    async def _publish_event(
        self,
        task: TaskRecord,
        run: RunRecord,
        event_type: AgentEventType,
        payload: dict[str, Any] | None,
    ) -> None:
        """发布一条生命周期事件 —— **失败只记 warning**。

        **事件是观测数据** —— 它发布失败**不该让整个执行失败**
        （与 Harness 侧节点同一条纪律，规格 D1）。

        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param event_type: 事件类型。
        :param payload: 事件载荷。
        """
        if self._events is None:
            return
        try:
            await self._events.publish(
                str(task.id), event_type.value, payload, str(run.id)
            )
        except Exception:
            logger.warning(
                "发布生命周期事件失败（已忽略）：event_type=%s task_id=%s",
                event_type.value,
                task.id,
                exc_info=True,
            )

    async def _register_checkpoint_reference(
        self,
        task: TaskRecord,
        run: RunRecord,
        lease: LeaseGrant,
    ) -> None:
        """登记 Checkpoint 引用 —— **登记的是「对照过的」引用**（规格 §10.4）。

        **对照过** —— ``checkpoint_id`` 是从 Checkpointer **读回来**的
        （``aget_tuple``），不是执行器自报的。这正是基线 §5.3
        「恢复时以 Checkpointer 中实际可用的状态为准」在登记路径上的体现。

        **登记前校验租约有效性** —— 执行权校验点仍在**编排层**
        （ADR-0033 D4）。

        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param lease: 本次执行的租约凭证。
        """
        if self._checkpointer is None or self._checkpoints is None:
            return
        if not await self._lease_is_valid(lease):
            logger.warning("失权后不登记 Checkpoint 引用：run_id=%s", run.id)
            return

        thread_id = await self._resolve_thread_id(task)
        if thread_id is None:
            return

        try:
            checkpoint = await self._checkpointer.aget_tuple(
                {"configurable": {"thread_id": thread_id}}
            )
        except Exception:
            logger.exception("读取 Checkpoint 失败（已忽略）：task_id=%s", task.id)
            return
        if checkpoint is None:
            return

        configurable = _configurable_of(checkpoint)
        checkpoint_id = configurable.get("checkpoint_id")
        if not isinstance(checkpoint_id, str) or not checkpoint_id:
            return
        checkpoint_ns = configurable.get("checkpoint_ns")

        try:
            await self._checkpoints.register_reference(
                task_id=str(task.id),
                run_id=str(run.id),
                thread_id=thread_id,
                checkpoint_id=checkpoint_id,
                checkpoint_ns=checkpoint_ns if isinstance(checkpoint_ns, str) else None,
                metadata={"attempt": run.attempt, "run_id": str(run.id)},
            )
        except Exception:
            logger.exception("登记 Checkpoint 引用失败（已忽略）：task_id=%s", task.id)

    async def _resolve_thread_id(self, task: TaskRecord) -> str | None:
        """反查会话的 ``thread_id`` —— **与 Checkpointer 的线程对齐**。

        **为什么取 ``agent_session.thread_id``**（ADR-0042 D11）——
        该列已存在且 ``UNIQUE NOT NULL``，且与 Checkpoint 协调器既有的
        ``_assert_thread_matches`` 校验**直接对齐**。

        :param task: Task 领域值对象。
        :return: 线程标识；会话不存在时返回 ``None``。
        """
        async with self._read_scope() as session:
            agent_session = await self._sessions.find_by_id(session, task.session_id)
        if agent_session is None:
            return None
        return str(agent_session.thread_id)

    async def _append_assistant_message(
        self,
        session: Any,
        *,
        task: TaskRecord,
        run: RunRecord,
        answer: str,
    ) -> tuple[bool, uuid.UUID | None]:
        """落一条 **assistant 消息**，带上 ``task_id`` 与 ``run_id``。

        **这是 R3 的落点**（ADR-0019 §2.2 / ADR-0041 D4）——
        「经 Task 执行的助手消息必须有 ``task_id``」由应用层保证。

        **落在 SAVEPOINT 里** —— 落库失败时只回滚这一段，
        外层事务仍然可用，于是**终态照常推进**（规格 D20：
        执行成功是**事实**，消息写不进去是**另一个**故障）。
        「Task 成功但无 assistant 消息」的补偿扫描**属切片 D**。

        :param session: 当前写事务的会话。
        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :param answer: 答复文本。
        :return: ``(落库是否成功, 消息标识)`` —— 失败时标识符为 ``None``。
        """
        try:
            async with session.begin_nested():
                record = await self._messages.append_message(
                    session,
                    tenant_id=task.tenant_id,
                    session_id=task.session_id,
                    role=MessageRole.ASSISTANT.value,
                    content=answer,
                    task_id=task.id,
                    run_id=run.id,
                )
                message_id = getattr(record, "id", None)
                if message_id is None:
                    # **没有标识符的消息** —— 视为落库失败（载荷要求恒带
                    # ``message_id``；规格 §7.1）。
                    raise RuntimeError("消息记录没有标识符 —— 视为落库失败")
                return True, message_id
        except Exception:
            logger.exception(
                "落 assistant 消息失败（终态不受影响）：run_id=%s task_id=%s",
                run.id,
                task.id,
            )
            return False, None

    async def _lease_is_valid(self, lease: LeaseGrant) -> bool:
        """判定租约**是否仍然有效**（未释放且未过期）。

        :param lease: 租约凭证。
        :return: 仍然有效返回 ``True``。
        """
        async with self._read_scope() as session:
            return await self._lease_manager.is_valid(
                session, lease.lease_id, fencing_token=lease.fencing_token
            )

    async def _release_lease(self, lease: LeaseGrant) -> None:
        """释放租约 —— **失败不抛**（清理失败不该盖住真正的失败原因）。

        :param lease: 租约凭证。
        """
        try:
            async with self._write_scope() as session:
                await self._lease_manager.release(
                    session, lease.lease_id, fencing_token=lease.fencing_token
                )
        except Exception:
            logger.exception("释放租约失败（已忽略）：lease_id=%s", lease.lease_id)

    async def _build_context(
        self,
        contract: TaskDispatchMessage,
        task: TaskRecord,
        run: RunRecord,
    ) -> ExecutionContext:
        """构造**可信执行上下文** —— 身份一律来自数据库，不来自消息。

        :param contract: 消息契约。
        :param task: Task 领域值对象。
        :param run: Run 领域值对象。
        :return: 执行上下文。
        """
        roles: tuple[str, ...] = ()
        if self._roles is not None:
            async with self._read_scope() as session:
                roles = tuple(
                    await self._roles.list_role_codes(session, task.tenant_id, task.user_id)
                )
        thread_id = await self._resolve_thread_id(task)
        return ExecutionContext(
            tenant_id=str(task.tenant_id),
            user_id=str(task.user_id),
            roles=roles,
            request_id=str(contract.event_id),
            session_id=str(task.session_id),
            task_id=str(task.id),
            run_id=str(run.id),
            # **线程标识** —— Checkpointer 靠它把 Graph State 落到
            # 「会话级」的线上（ADR-0042 D11）。
            thread_id=thread_id,
        )

    @staticmethod
    def _extract_query(task: TaskRecord) -> str:
        """从 Task 的输入载荷里取出用户输入。

        :param task: Task 领域值对象。
        :return: 用户输入文本。
        :raises ValueError: 输入载荷里没有非空的 ``query``。
        """
        payload = task.input_payload or {}
        query = payload.get(QUERY_FIELD)
        if not isinstance(query, str) or not query.strip():
            raise ValueError(
                f"Task {task.id} 的输入载荷里没有非空的 {QUERY_FIELD!r} —— 无法执行"
            )
        return query


class WorkerConsumer:
    """Worker 的**消费循环** —— 驱动端口的 consume 迭代器。

    **迭代器是消费的生命周期句柄**（端口语义）—— 停机时取消迭代即
    「停止取新消息」；端口在迭代结束时**等在途任务收尾**（规格 §9.1
    的优雅停机口径）。

    :param port: 消息端口。
    :param queue: 消费队列名。
    :param handler: 消息处理入口。
    """

    def __init__(
        self,
        *,
        port: MessagePort,
        queue: str,
        handler: TaskDispatchHandler,
    ) -> None:
        """构造消费循环（**不建立连接**）。"""
        self._port = port
        self._queue = queue
        self._handler = handler

    async def run(self, *, stop: asyncio.Event) -> None:
        """消费直到收到停机信号。

        :param stop: 停机信号。
        """
        iteration = asyncio.create_task(self._consume(), name="agent-worker-consume")
        stopping = asyncio.create_task(stop.wait(), name="agent-worker-stop")
        #: 是否**已经**取消过迭代任务 —— **绝不取消第二次**。
        #:
        #: **第二次取消会打断端口的收尾** —— 第一次取消让生成器进入
        #: ``finally``（取消消费者、等在途收尾）；第二次取消会把那个
        #: 「取消消费者」的 RPC 一起打断，``aio_pika`` 随即**关掉整个通道**
        #: （实测：停机后通道不可用）。
        cancelled = False
        try:
            done, pending = await asyncio.wait(
                {iteration, stopping}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            cancelled = True
            if iteration in done:
                # **消费循环提前结束** —— 端口实现异常退出；异常原样上抛，
                # 让进程按「启动失败」处理，而不是静默地不再消费。
                error = iteration.exception()
                if error is not None:
                    raise error
        finally:
            stopping.cancel()
            await asyncio.gather(stopping, return_exceptions=True)
            if not cancelled:
                iteration.cancel()
            await asyncio.gather(iteration, return_exceptions=True)

    async def _consume(self) -> None:
        """迭代端口暴露的「已处理消息」视图 —— **只做观察与记录**。

        **处理责任在 handler**（端口语义）：这里收到的是**已经处理完**
        的消息，用途只有日志与排障。
        """
        async for message in self._port.consume(self._queue, handler=self._handler):
            logger.info(
                "消息已处理：routing_key=%s delivery_tag=%s",
                message.routing_key,
                message.delivery_tag,
            )


def _configurable_of(checkpoint: Any) -> dict[str, Any]:
    """从 checkpoint 元组里取出 ``configurable`` 段。

    **为什么容错** —— 上游的返回形状是 ``CheckpointTuple``，
    其 ``config`` 是 ``RunnableConfig``；但本模块**不 import 上游的类型**
    （Checkpointer 的实现包有唯一归属），因此按「有就用、没有就空」处理。

    :param checkpoint: checkpoint 元组。
    :return: ``configurable`` 字典（取不到时为空字典）。
    """
    config = getattr(checkpoint, "config", None)
    if not isinstance(config, dict):
        return {}
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return {}
    return configurable


def _error_category(error: Exception | None) -> str:
    """把异常映射到 ``error_code`` 的取值域（DDL 的 CHECK 约束）。

    **只映射到既有枚举** —— ``error_code`` 列的取值域由
    :class:`~enterprise_agent.shared.enums.ErrorCategory` 收敛，
    写别的值会被数据库拒绝。

    :param error: 失败时的异常。
    :return: 错误分类。
    """
    if isinstance(error, TimeoutError):
        return ErrorCategory.TIMEOUT.value
    return ErrorCategory.INTERNAL_ERROR.value


def _error_summary(error: Exception | None) -> str:
    """把异常压成一条**可落库**的诊断文本。

    **脱敏** —— 异常文本里可能夹带连接串（含明文口令），而这一列会进
    数据库、进运维看板（CLAUDE.md §4 红线 11 / 14）。

    :param error: 失败时的异常。
    :return: 诊断摘要；无异常时返回空串。
    """
    if error is None:
        return ""
    return redact_connection_urls_in_text(f"{type(error).__name__}: {error}")
