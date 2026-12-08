"""Maintenance Worker 的**恢复请求处理**与**消费循环**（组合层）。

（Phase 2.0d · 切片 D · EA-2D0-T09 · ADR-0044 D4 / D13 / D14）

**这个模块是什么** —— 把一条「请来恢复这个 Task」的消息变成
**一次真的恢复**：

.. code-block:: text

    收到消息
      ├─ 反序列化 → TaskRecoveryRequestedMessage（不合契约 → 抛错 → NACK 进死信）
      ├─ 取 Task 行（**租户由行反查**，不信消息里的 tenant_id）
      ├─ 执行恢复动作（三件事同事务）：
      │    ① 旧 Run → LOST
      │    ② Task RUNNING → RETRYING → QUEUED（两跳）
      │    ③ 登记新 attempt 的派发事件（TASK_CREATED ⇒ Agent Worker 零改动）
      ├─ 补登记缺失的 Checkpoint 引用（读 Checkpointer → register_reference）
      └─ 返回 = 消息被确认（ACK）

**为什么重复投递是安全的**（ADR-0044 D13 / D15）—— 三件事各自幂等：
条件 UPDATE（状态机仲裁）+ 唯一索引（事件去重）+ 终态容忍。
同一个恢复请求被投两次 ⇒ 收敛到**同一个结果**。

**它不做** —— 不判定（那是 Scheduler 的事）、不执行 Agent 图
（那是 Agent Worker 的事）、不实现 DLQ 消费者（运维范畴）。

**读 Checkpointer 的动作在这里**（ADR-0044 D5）—— 守卫规则十二：
``runtime/`` 不得 import ``langgraph`` ⇒ 读 Checkpointer 实际状态
必须由**组合层**发起。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Protocol

from enterprise_agent.runtime.errors import TaskNotFoundError
from enterprise_agent.runtime.messaging.contracts import parse_task_recovery_request
from enterprise_agent.runtime.ports.messaging_port import MessagePort, ReceivedMessage
from enterprise_agent.runtime.recovery.orchestration import RecoveryOrchestrator
from enterprise_agent.runtime.scopes import SessionScope
from enterprise_agent.runtime.task.repository import TaskRepository

logger = logging.getLogger(__name__)

__all__ = ["CheckpointReader", "RecoveryConsumer", "RecoveryRequestHandler"]


class CheckpointReader(Protocol):
    """读取 Checkpointer 最新 checkpoint 的**窄接口**。

    **为什么是 Protocol** —— Checkpointer 的**实现包**的唯一合法归属是
    ``infrastructure/database/``（架构守卫规则五）；组合层不 import 它的
    实现，只声明**用到的那个方法**。

    **与 Agent Worker 侧同一协议** —— 两个进程读 Checkpointer 的方式
    **必须同形**，否则「Worker 登记的引用」与「MW 补登记的引用」会读出
    不同的东西。
    """

    async def aget_tuple(self, config: Any) -> Any:
        """读回某个线程的最新 checkpoint。

        :param config: LangGraph 的 ``RunnableConfig`` —— 至少带
            ``configurable.thread_id``。
        :return: checkpoint 元组；该线程还没有 checkpoint 时返回 ``None``。
        """
        ...


class RecoveryRequestHandler:
    """「请来恢复这个 Task」这条消息的处理入口。

    **依赖注入**：仓储、编排器、事务作用域全部外部注入 ——
    生产代码不感知「连接从哪来」。

    :param tasks: Task 仓储 —— 按消息里的 ``task_id`` 反查租户与归属。
    :param orchestrator: 恢复编排器 —— 执行恢复动作。
    :param write_scope: **写会话作用域**（恢复动作与补登记共用的事务）。
    :param checkpoint_reader: Checkpointer 读取口（``aget_tuple`` 形状，
        与 Agent Worker 侧同一协议）；``None`` 时不补登记引用。
    :param checkpoint_coordinator: Checkpoint 引用协调器；``None`` 时不补登记。
    :param sessions: 会话仓储 —— 反查 ``thread_id``（Checkpoint 用）。
    """

    def __init__(
        self,
        *,
        tasks: TaskRepository,
        orchestrator: RecoveryOrchestrator,
        write_scope: SessionScope,
        checkpoint_reader: CheckpointReader | None = None,
        checkpoint_coordinator: Any | None = None,
        sessions: Any | None = None,
    ) -> None:
        """构造处理器（**不建立连接**）。"""
        self._tasks = tasks
        self._orchestrator = orchestrator
        self._write_scope = write_scope
        self._checkpoint_reader = checkpoint_reader
        self._checkpoints = checkpoint_coordinator
        self._sessions = sessions

    async def __call__(self, message: ReceivedMessage) -> None:
        """处理一条消息。

        **正常返回 = 消息被确认（ACK）**；抛异常 = 消息被拒绝（NACK，
        不重新入队，去处是死信队列）—— 确认语义由端口适配器独占。

        :param message: 已收到的消息。
        :raises TaskNotFoundError: 消息指向的 Task 不存在（毒消息）。
        :raises pydantic.ValidationError: 载荷不符合消息契约（毒消息）。
        """
        contract = parse_task_recovery_request(message.body)

        task = await self._load_task(contract.task_id)
        if task is None:
            # **毒消息** —— Task 不存在，再投一次也找不到。明确失败，
            # 让它进死信队列，而不是无声消失。
            raise TaskNotFoundError(task_id=contract.task_id)

        async with self._write_scope() as session:
            outcome = await self._orchestrator.recover(
                session,
                tenant_id=task.tenant_id,
                task_id=task.id,
                session_id=task.session_id,
                attempt=contract.attempt,
            )

            logger.info(
                "恢复动作完成：task_id=%s recovered=%s exhausted=%s "
                "already_terminal=%s new_attempt=%s",
                task.id,
                outcome.recovered,
                outcome.exhausted,
                outcome.already_terminal,
                outcome.new_attempt,
            )

            await self._repair_checkpoint_reference(
                session,
                task_id=task.id,
                session_id=task.session_id,
                run_id=outcome.new_attempt,
            )

    async def _load_task(self, task_id: uuid.UUID) -> Any:
        """按消息里的 ``task_id`` 取 Task 行。

        **租户由行反查** —— 消息里的 ``tenant_id`` **不可信**
        （RabbitMQ 不是权限来源，CLAUDE.md §4 红线 9 的同构纪律）。
        """
        async with self._write_scope() as session:
            return await self._tasks.find_by_id(session, task_id)

    async def _repair_checkpoint_reference(
        self,
        session: Any,
        *,
        task_id: uuid.UUID,
        session_id: uuid.UUID,
        run_id: int | None,
    ) -> None:
        """补登记**缺失**的 Checkpoint 引用（ADR-0044 D5）。

        **只增不减** —— 引用表缺 ``(thread_id, checkpoint_id)`` ⇒ 补登记；
        引用存在而 Checkpointer **没有**对应状态 ⇒ 以 Checkpointer 为准，
        **不据此恢复**、**不删除引用行**。

        **走既有 ``register_reference``** —— 它**已幂等**且**已明许跨 Run 复用**
        （ADR-0036 D2）⇒ 不扩 Ports（ADR-0033 D12 的终局结论）。

        **失败不冒泡** —— 补登记是**修复动作**，不是恢复动作本身；
        它的失败不该让整条恢复请求重投。
        """
        if self._checkpoint_reader is None or self._checkpoints is None:
            return
        if run_id is None:
            # 没有新 attempt ⇒ 没有要补登记的 Run。
            return

        thread_id = await self._resolve_thread_id(session_id)
        if thread_id is None:
            return

        try:
            checkpoint = await self._checkpoint_reader.aget_tuple(
                {"configurable": {"thread_id": thread_id}}
            )
        except Exception:
            logger.exception("读取 Checkpoint 失败（已忽略）：task_id=%s", task_id)
            return
        if checkpoint is None:
            # **该 thread 上没有 checkpoint** —— 没有可登记的引用。
            return

        configurable = _configurable_of(checkpoint)
        checkpoint_id = configurable.get("checkpoint_id")
        if not isinstance(checkpoint_id, str) or not checkpoint_id:
            return
        checkpoint_ns = configurable.get("checkpoint_ns")

        try:
            await self._checkpoints.register_reference(
                task_id=str(task_id),
                run_id=str(run_id),
                thread_id=thread_id,
                checkpoint_id=checkpoint_id,
                checkpoint_ns=checkpoint_ns if isinstance(checkpoint_ns, str) else None,
                metadata={"repaired": True},
            )
        except Exception:
            logger.exception("补登记 Checkpoint 引用失败（已忽略）：task_id=%s", task_id)

    async def _resolve_thread_id(self, session_id: uuid.UUID) -> str | None:
        """反查会话的 ``thread_id`` —— **与 Checkpointer 的线程对齐**。

        **为什么取 ``agent_session.thread_id``**（ADR-0042 D11）——
        该列已存在且 ``UNIQUE NOT NULL``，且与 Checkpoint 协调器既有的
        ``_assert_thread_matches`` 校验**直接对齐**。

        :param session_id: 目标 Task 所属会话。
        :return: 线程标识；会话不存在时返回 ``None``。
        """
        if self._sessions is None:
            return None
        try:
            async with self._write_scope() as session:
                agent_session = await self._sessions.find_by_id(session, session_id)
        except Exception:
            logger.exception("反查 thread_id 失败（已忽略）：session_id=%s", session_id)
            return None
        if agent_session is None:
            return None
        return str(agent_session.thread_id)


class RecoveryConsumer:
    """Maintenance Worker 的**消费循环** —— 驱动端口的 consume 迭代器。

    **迭代器是消费的生命周期句柄**（端口语义）—— 停机时取消迭代即
    「停止取新消息」；端口在迭代结束时**等在途任务收尾**。

    :param port: 消息端口。
    :param queue: 消费队列名（维护队列）。
    :param handler: 消息处理入口。
    """

    def __init__(
        self,
        *,
        port: MessagePort,
        queue: str,
        handler: RecoveryRequestHandler,
    ) -> None:
        """构造消费循环（**不建立连接**）。"""
        self._port = port
        self._queue = queue
        self._handler = handler

    async def run(self, *, stop: asyncio.Event) -> None:
        """消费直到收到停机信号。

        :param stop: 停机信号。
        """
        iteration = asyncio.create_task(self._consume(), name="maintenance-consume")
        stopping = asyncio.create_task(stop.wait(), name="maintenance-stop")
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

        **处理责任在 handler**（端口语义）：这里收到的是**已经处理完**的消息。
        """
        async for message in self._port.consume(self._queue, handler=self._handler):
            logger.info(
                "恢复请求已处理：routing_key=%s delivery_tag=%s",
                message.routing_key,
                message.delivery_tag,
            )


def _configurable_of(checkpoint: Any) -> dict[str, Any]:
    """从 checkpoint 元组里取出 ``configurable`` 段（**容错**）。

    上游的返回形状是 ``CheckpointTuple``，其 ``config`` 是 ``RunnableConfig``；
    本模块**不 import 上游的类型**（Checkpointer 的实现包有唯一归属），
    因此按「有就用、没有就空」处理。
    """
    config = getattr(checkpoint, "config", None)
    if not isinstance(config, dict):
        return {}
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return {}
    return configurable
